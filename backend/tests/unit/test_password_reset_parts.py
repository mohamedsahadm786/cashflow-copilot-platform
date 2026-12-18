"""6.6d's pure parts: the reset and notice e-mails, the MIME the platform mailbox sends, the
ID-token address check, the platform KMS context, the new limits and settings, and the gmail
platform mailer against a fake Google (connected / not connected, the daily cap, retries,
Google refusing). The database halves run against Postgres in
tests/integration/test_password_reset.py."""

from __future__ import annotations

import base64
import datetime as dt
import email
import json
from contextlib import asynccontextmanager
from email import policy
from typing import Any

import pytest

from cashflow.auth.reset import GENERIC_ANSWER, reset_link
from cashflow.config import PlatformMailerKind
from cashflow.connectors.mail.gmail import GMAIL_READONLY, GMAIL_SEND
from cashflow.connectors.mail.gmail_connect import ConnectError
from cashflow.onboarding import mailer as mailer_module
from cashflow.onboarding import platform_mailbox as pm
from cashflow.onboarding.mailer import (
    GmailPlatformMailer,
    Mail,
    build_mime,
    html_of,
    mailer_from_settings,
    password_changed_mail,
    reset_mail,
    sso_only_mail,
)
from cashflow.ratelimit import Rules
from cashflow.security.envelope import LocalKms, context_for, seal
from tests.conftest import make_settings
from tests.fake_google import CLIENT_ID, SECRET_IN_BODY, FakeGoogle, google_claims, id_token

NOW = dt.datetime(2026, 12, 18, 9, 0, tzinfo=dt.UTC)
SENDER = "copilot.sender@gmail.example"
LINK = "https://app.example.test/reset-password#token=" + "A" * 43


# ---------------------------------------------------------------- texts and links
def test_reset_links_carry_the_token_in_the_fragment() -> None:
    assert (
        reset_link("https://app.example/", "tok") == "https://app.example/reset-password#token=tok"
    )
    assert (
        reset_link("https://app.example", "tok", platform=True)
        == "https://app.example/platform/reset-password#token=tok"
    )


def test_the_generic_answer_names_no_account() -> None:
    assert GENERIC_ANSWER.startswith("If this e-mail has an account")


def test_the_reset_mail_has_the_link_and_its_lifetime() -> None:
    mail = reset_mail("hana@harbor.example", "Harborline", LINK, 30)
    assert mail.kind == "password_reset" and mail.to == "hana@harbor.example"
    assert LINK in mail.text and "30 minutes" in mail.text and "Harborline" in mail.text


def test_the_sso_only_mail_has_no_link_and_says_how_to_sign_in() -> None:
    mail = sso_only_mail("sam@harbor.example", "Harborline")
    assert mail.kind == "sso_only"
    assert "http" not in mail.text
    assert "Microsoft" in mail.text and "Google" in mail.text


def test_the_password_changed_notice() -> None:
    mail = password_changed_mail("hana@harbor.example", "Harborline", NOW)
    assert mail.kind == "password_changed"
    assert "18 Dec 2026 09:00 UTC" in mail.text and "signed out" in mail.text


def test_html_escapes_and_links() -> None:
    page = html_of("Hi <b>there</b> & you\n\nOpen:\n" + LINK)
    assert "&lt;b&gt;there&lt;/b&gt; &amp; you" in page
    assert f'<a href="{LINK}">{LINK}</a>' in page


def test_the_mime_message() -> None:
    msg = build_mime(reset_mail("hana@harbor.example", "Harborline", LINK, 30), SENDER, NOW)
    parsed = email.message_from_bytes(msg.as_bytes(), policy=policy.default)
    assert parsed["From"] == f"Cashflow Copilot <{SENDER}>"
    assert parsed["To"] == "hana@harbor.example"
    assert parsed["Message-ID"].endswith("@gmail.example>")
    assert parsed.get_content_type() == "multipart/alternative"
    kinds = [part.get_content_type() for part in parsed.iter_parts()]
    assert kinds == ["text/plain", "text/html"]
    assert LINK in parsed.get_body(("plain",)).get_content()  # type: ignore[union-attr]
    assert f'href="{LINK}"' in parsed.get_body(("html",)).get_content()  # type: ignore[union-attr]


# ---------------------------------------------------------------- settings and limits
def test_the_new_limits_and_settings() -> None:
    settings = make_settings()
    rules = Rules.from_settings(settings)
    assert (rules.reset_ip.capacity, rules.reset_ip.period_seconds) == (20, 3600)
    assert (rules.reset_account.capacity, rules.reset_account.period_seconds) == (3, 3600)
    assert settings.password_reset_ttl_minutes == 30
    assert settings.platform_mail_daily_cap == 400
    with pytest.raises(ValueError, match="platform_mail_daily_cap"):
        make_settings(platform_mail_daily_cap=501)  # over Google's own limit
    gmail = mailer_from_settings(make_settings(platform_mailer="gmail"))
    assert isinstance(gmail, GmailPlatformMailer) and gmail.sends is True
    assert PlatformMailerKind("gmail") is PlatformMailerKind.GMAIL


def test_the_platform_context_is_never_a_tenants() -> None:
    ctx = json.loads(pm.platform_mail_context())
    assert "tenant_id" not in ctx and ctx["scope"] == "platform"
    kms = LocalKms(bytes(32))
    sealed = seal(kms, "1//refresh", pm.platform_mail_context())
    from cashflow.security.envelope import DecryptionError, open_sealed

    with pytest.raises(DecryptionError):
        open_sealed(kms, sealed, context_for("00000000-0000-0000-0000-000000000000", "gmail"))


# ---------------------------------------------------------------- the connect checks
def test_the_consent_asks_for_send_only() -> None:
    url = pm.authorization_url(FakeGoogle().app(), "https://x/cb", "state-1", "v" * 43)
    assert "gmail.send" in url and "gmail.readonly" not in url and "gmail.modify" not in url
    assert "scope=openid+email+https" in url and "code_challenge_method=S256" in url


def test_the_address_comes_from_a_checked_id_token() -> None:
    assert pm.email_from_id_token(id_token(google_claims("Copilot@Gmail.example")), CLIENT_ID) == (
        "copilot@gmail.example"
    )
    for bad in (
        None,
        "not-a-jwt",
        id_token(google_claims(SENDER, aud="someone-else")),
        id_token(google_claims(SENDER, iss="https://evil.example")),
        id_token(google_claims(SENDER, email_verified=False)),
        id_token({k: v for k, v in google_claims(SENDER).items() if k != "email"}),
    ):
        with pytest.raises(ConnectError):
            pm.email_from_id_token(bad, CLIENT_ID)


async def test_a_grant_with_a_read_scope_is_refused() -> None:
    google = FakeGoogle(
        granted_scope=f"openid {pm.USERINFO_EMAIL} {GMAIL_SEND} {GMAIL_READONLY}",
        id_token_claims=google_claims(SENDER),
    )
    app = google.app()
    code, _, redirect = google.authorize(pm.authorization_url(app, "https://x/cb", "s", "v" * 43))
    with pytest.raises(ConnectError, match=r"gmail\.send"):
        await pm.exchange(app, code, redirect, "v" * 43)


async def test_a_send_only_grant_gives_the_address() -> None:
    google = FakeGoogle(
        granted_scope=f"openid {pm.USERINFO_EMAIL} {GMAIL_SEND}",
        id_token_claims=google_claims(SENDER),
    )
    app = google.app()
    code, _, redirect = google.authorize(pm.authorization_url(app, "https://x/cb", "s", "v" * 43))
    address, grant = await pm.exchange(app, code, redirect, "v" * 43)
    assert address == SENDER and grant.refresh_token in google.refresh_tokens


# ---------------------------------------------------------------- the gmail platform mailer
class _Session:
    def add(self, obj: Any) -> None:
        pass

    async def flush(self) -> None:
        pass

    @asynccontextmanager
    async def begin(self) -> Any:
        yield self


class _Sessions:
    """Stands in for the sessionmaker: the audit rows are recorded by a patched function."""

    @asynccontextmanager
    async def __call__(self) -> Any:
        yield _Session()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    google = FakeGoogle(granted_scope=GMAIL_SEND)
    kms = LocalKms(bytes(32))
    token = google.new_refresh_token()
    state: dict[str, Any] = {
        "google": google,
        "audits": [],
        "errors": [],
        "count": 0,
        "connected": True,
    }

    async def load(sm: Any) -> pm.Mailbox | None:
        if not state["connected"]:
            return None
        return pm.Mailbox(
            SENDER,
            seal(kms, token, pm.platform_mail_context()),
            (GMAIL_SEND,),
            None,
            0,
            "an old error",
            NOW,
        )

    async def reserve(sm: Any, today: dt.date, cap: int) -> int | None:
        if state["count"] >= cap:
            return None
        state["count"] += 1
        return int(state["count"])

    async def record_error(sm: Any, message: str | None) -> None:
        state["errors"].append(message)

    async def audit(s: Any, **row: Any) -> None:
        state["audits"].append(row)

    monkeypatch.setattr(pm, "load_mailbox", load)
    monkeypatch.setattr(pm, "reserve_send", reserve)
    monkeypatch.setattr(pm, "record_error", record_error)
    monkeypatch.setattr(mailer_module, "platform_audit", audit)
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    mailer = GmailPlatformMailer(
        make_settings(platform_mailer="gmail", platform_mail_daily_cap=2),
        app=google.app(),
        kms=kms,
        clock=lambda: NOW,
        sleep=sleep,
    )
    mailer.bind(_Sessions())  # type: ignore[arg-type]
    state["mailer"], state["sleeps"] = mailer, sleeps
    return state


MAIL = Mail("hana@harbor.example", "Reset your password", f"Open:\n{LINK}", "password_reset")


async def test_gmail_sends_from_the_connected_mailbox(world: dict[str, Any]) -> None:
    google: FakeGoogle = world["google"]
    assert await world["mailer"].send(MAIL) is True
    ((_, raw),) = google.sent.items()
    msg = email.message_from_bytes(raw, policy=policy.default)
    assert msg["From"] == f"Cashflow Copilot <{SENDER}>" and msg["To"] == "hana@harbor.example"
    assert google.calls["messages"] == 1  # one send, no search (no read scope)
    (row,) = world["audits"]
    assert row["action"] == "platform.mail_sent"
    assert row["details"]["to_domain"] == "harbor.example"
    assert "hana@" not in json.dumps(row)  # a tenant person's address never in the platform log
    assert world["errors"] == [None]  # the old error is cleared after a good send


async def test_not_connected_is_not_sent_and_audited(world: dict[str, Any]) -> None:
    world["connected"] = False
    assert await world["mailer"].send(MAIL) is False
    assert world["audits"][0]["details"]["reason"] == "mailbox_not_connected"


async def test_the_daily_cap(world: dict[str, Any]) -> None:
    mailer = world["mailer"]
    assert await mailer.send(MAIL) and await mailer.send(MAIL)
    assert await mailer.send(MAIL) is False  # cap 2
    assert world["audits"][-1]["details"]["reason"] == "daily_cap_reached"
    assert len(world["google"].sent) == 2


async def test_a_transient_error_is_retried(world: dict[str, Any]) -> None:
    world["google"].fail("messages", 503, 429)
    assert await world["mailer"].send(MAIL) is True
    assert world["sleeps"] == [1.0, 2.0]


async def test_three_transient_errors_give_up(world: dict[str, Any]) -> None:
    world["google"].fail("messages", 503, 503, 503)
    assert await world["mailer"].send(MAIL) is False
    assert world["audits"][-1]["details"]["reason"].startswith("google_unavailable")


async def test_a_revoked_token_says_reconnect(world: dict[str, Any]) -> None:
    world["google"].revoke_all()
    assert await world["mailer"].send(MAIL) is False
    assert world["audits"][-1]["details"]["reason"] == "authorization_expired"
    assert "connect again" in world["errors"][-1]


async def test_a_permanent_refusal_is_recorded(world: dict[str, Any]) -> None:
    world["google"].fail("messages", 400)
    assert await world["mailer"].send(MAIL) is False
    assert world["audits"][-1]["details"]["reason"].startswith("refused")
    assert SECRET_IN_BODY not in json.dumps(world["audits"])  # never Google's body


async def test_without_a_google_client_nothing_breaks() -> None:
    mailer = GmailPlatformMailer(make_settings(platform_mailer="gmail"))
    assert mailer.app is None
    assert await mailer.send(MAIL) is False  # not bound, no client: False, no exception


def test_id_token_helper_is_base64url() -> None:
    payload = id_token({"email": SENDER}).split(".")[1]
    assert json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["email"]
