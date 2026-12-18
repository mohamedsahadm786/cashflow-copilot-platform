"""Onboarding's pure parts (6.6c, ADR-043): the SSRF guard, the invitation mailers and text,
the settings rules, the platform token's audience, slugs and e-mails, and the MCP fix that a
paid invoice is never "days overdue"."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cashflow.auth.keys import load_signing_key
from cashflow.auth.tokens import InvalidTokenError, TokenIssuer
from cashflow.config import PlatformMailerKind, onboarding_problems
from cashflow.db.enums import InvoiceStatus, PlatformRole, Role
from cashflow.mcp.queries import owed_days_overdue
from cashflow.onboarding.invites import InviteError, clean_email, invite_link
from cashflow.onboarding.mailer import (
    FileMailer,
    LogMailer,
    Mail,
    NoMailer,
    SesMailer,
    invitation_mail,
    mailer_from_settings,
)
from cashflow.platform.tenants import CompanyError, clean_slug
from cashflow.security.egress import EgressRefusedError, check_connector_url, is_public
from tests.conftest import make_settings

NOW = dt.datetime(2026, 12, 18, 9, 0, tzinfo=dt.UTC)


# ---------------------------------------------------------------- the SSRF guard
@pytest.mark.parametrize(
    "address",
    [
        "10.0.3.7",
        "172.16.0.1",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",  # cloud metadata
        "169.254.170.23",  # the EKS Pod Identity agent
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",  # noqa: S104  (an address under test, not a bind)
        "224.0.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:10.0.0.1",  # an IPv4-mapped private address
    ],
)
def test_internal_addresses_are_not_public(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize("address", ["93.184.215.14", "2606:4700::1111", "8.8.8.8"])
def test_internet_addresses_are_public(address: str) -> None:
    assert is_public(address)


def _dns(answer: list[str]) -> Any:
    async def resolve(host: str, port: int) -> list[str]:
        return answer

    return resolve


async def test_a_public_https_url_passes_and_is_normalised() -> None:
    url = await check_connector_url(
        "https://erp.example.com/", allow_http=False, resolver=_dns(["93.184.215.14"])
    )
    assert url == "https://erp.example.com"


@pytest.mark.parametrize(
    ("url", "answer", "code"),
    [
        ("https://erp.example.com", ["93.184.215.14", "10.0.0.5"], "blocked_address"),  # any
        ("https://erp.example.com", [], "unreachable"),
        ("http://erp.example.com", ["93.184.215.14"], "https_required"),
        ("https://erp.example.com?db=x", ["93.184.215.14"], "bad_url"),
        ("https://erp.example.com#x", ["93.184.215.14"], "bad_url"),
        ("https://u:p@erp.example.com", ["93.184.215.14"], "bad_url"),
        ("erp.example.com", ["93.184.215.14"], "bad_url"),
        ("https://erp.example.com:99999", ["93.184.215.14"], "bad_url"),
    ],
)
async def test_refused_urls_say_why(url: str, answer: list[str], code: str) -> None:
    with pytest.raises(EgressRefusedError) as e:
        await check_connector_url(url, allow_http=False, resolver=_dns(answer))
    assert e.value.code == code


async def test_a_listed_inside_host_skips_dns_and_may_use_http() -> None:
    async def never(host: str, port: int) -> list[str]:
        raise AssertionError("no DNS for a listed host")

    url = await check_connector_url(
        "http://odoo.odoo.svc.cluster.local:8069",
        allow_http=False,
        private_hosts=["odoo.odoo.svc.cluster.local"],
        resolver=never,
    )
    assert url == "http://odoo.odoo.svc.cluster.local:8069"


async def test_a_name_that_does_not_resolve_is_unreachable() -> None:
    async def fail(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    with pytest.raises(EgressRefusedError) as e:
        await check_connector_url("https://nowhere.example", allow_http=False, resolver=fail)
    assert e.value.code == "unreachable"


# ---------------------------------------------------------------- invitations, mail
def test_emails_and_links() -> None:
    assert clean_email("  Hana@Harbor.Example ") == "hana@harbor.example"
    for bad in ("hana", "hana@", "@x.example", "a b@x.example", "hana@x", "x" * 250 + "@a.ae"):
        with pytest.raises(InviteError):
            clean_email(bad)
    assert invite_link("https://app.example/", "tok") == "https://app.example/invite#token=tok"


def test_the_invitation_text_has_the_link_and_no_more() -> None:
    mail = invitation_mail(
        "hana@harbor.example", "Harborline", "tenant_admin", "Ops", "https://x/invite#token=t", NOW
    )
    assert mail.to == "hana@harbor.example"
    assert "Harborline" in mail.subject
    assert "tenant admin" in mail.text and "https://x/invite#token=t" in mail.text
    assert "18 Dec 2026 09:00 UTC" in mail.text


class FakeSes:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail = fail

    def send_email(self, **kwargs: Any) -> dict[str, str]:
        if self.fail:
            raise RuntimeError("MessageRejected: Email address is not verified")
        self.sent.append(kwargs)
        return {"MessageId": "m-1"}


async def test_ses_sends_exactly_to_the_typed_address() -> None:
    ses = FakeSes()
    mailer = SesMailer("invites@cashflow.example", "eu-north-1", client=ses)
    assert await mailer.send(Mail("hana@harbor.example", "Subject", "Body"))
    (call,) = ses.sent
    assert call["FromEmailAddress"] == "invites@cashflow.example"
    assert call["Destination"] == {"ToAddresses": ["hana@harbor.example"]}
    assert call["Content"]["Simple"]["Body"]["Text"]["Data"] == "Body"


async def test_a_refused_ses_send_returns_false_so_the_link_is_shown() -> None:
    mailer = SesMailer("invites@cashflow.example", "eu-north-1", client=FakeSes(fail=True))
    assert await mailer.send(Mail("hana@harbor.example", "S", "B")) is False


async def test_the_other_mailers(tmp_path: Path) -> None:
    mail = Mail("hana@harbor.example", "S", "B https://x/invite#token=t")
    assert NoMailer().sends is False and await NoMailer().send(mail) is False
    assert LogMailer().sends is False and await LogMailer().send(mail) is False
    files = FileMailer(tmp_path)
    assert await files.send(mail)
    (written,) = tmp_path.iterdir()
    assert "To: hana@harbor.example" in written.read_text(encoding="utf-8")


def test_the_mailer_follows_the_settings() -> None:
    assert isinstance(mailer_from_settings(make_settings()), NoMailer)
    ses = make_settings(
        platform_mailer="ses", ses_sender_email="i@x.example", aws_region="eu-north-1"
    )
    assert isinstance(mailer_from_settings(ses), SesMailer)
    assert isinstance(mailer_from_settings(make_settings(platform_mailer="log")), LogMailer)


def test_onboarding_settings_rules() -> None:
    ok = make_settings()
    assert onboarding_problems(ok) == []
    short = SimpleNamespace(**(ok.__dict__ | {"platform_bootstrap_token": _secret("x" * 10)}))
    assert "32 characters" in onboarding_problems(short)[0]  # type: ignore[arg-type]
    no_sender = SimpleNamespace(**(ok.__dict__ | {"platform_mailer": PlatformMailerKind.SES}))
    assert "SES_SENDER_EMAIL" in onboarding_problems(no_sender)[0]  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="PLATFORM_MAILER=file"):
        make_settings(
            platform_mailer="file",
            app_env="prod",
            local_master_key=None,
            kms_key_id="alias/x",
            llm_mode="live",
            s3_access_key=None,
            s3_secret_key=None,
        )
    with pytest.raises(ValueError, match="MCP_CLIENT_SECRET_HASHES"):
        make_settings(mcp_client_secret_hashes="claude-ai=abc")  # noqa: S106  (not a secret)


def _secret(value: str) -> Any:
    from pydantic import SecretStr

    return SecretStr(value)


# ---------------------------------------------------------------- tokens, slugs
def test_a_platform_token_is_never_a_tenant_token() -> None:
    s = make_settings()
    issuer = TokenIssuer(load_signing_key(s.jwt_private_key_path, s.jwt_public_key_path), "iss")
    staff = issuer.issue_platform_token(
        platform_user_id=uuid.uuid4(), role=PlatformRole.PLATFORM_ADMIN, now=dt.datetime.now(dt.UTC)
    )
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(staff)
    tenant = issuer.issue_access_token(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        role=Role.TENANT_ADMIN,
        now=dt.datetime.now(dt.UTC),
    )
    with pytest.raises(InvalidTokenError):
        issuer.verify_platform_token(tenant)
    assert issuer.verify_platform_token(staff).role is PlatformRole.PLATFORM_ADMIN


def test_company_codes() -> None:
    assert clean_slug(" Harborline ") == "harborline"
    assert clean_slug("harbor-line-2") == "harbor-line-2"
    for bad in (
        "h",
        "-harbor",
        "harbor-",
        "har--bor",
        "harbor_line",
        "admin",
        "platform",
        "x" * 64,
    ):
        with pytest.raises(CompanyError):
            clean_slug(bad)


# ---------------------------------------------------------------- MCP: days overdue (6.6c fix)
def _invoice(status: InvoiceStatus, open_amount: str) -> Any:
    return SimpleNamespace(
        status=status, open_amount=Decimal(open_amount), due_date=dt.date(2026, 11, 1)
    )


def test_a_paid_or_closed_invoice_is_never_days_overdue() -> None:
    today = dt.date(2026, 12, 11)
    assert owed_days_overdue(_invoice(InvoiceStatus.OPEN, "100.00"), today) == 40
    assert owed_days_overdue(_invoice(InvoiceStatus.PARTIALLY_PAID, "1.00"), today) == 40
    for status in (InvoiceStatus.PAID, InvoiceStatus.CREDITED, InvoiceStatus.CANCELLED):
        assert owed_days_overdue(_invoice(status, "0.00"), today) is None
    # Open in the ERP's words but nothing left to pay: nothing is overdue either.
    assert owed_days_overdue(_invoice(InvoiceStatus.OPEN, "0.00"), today) is None
