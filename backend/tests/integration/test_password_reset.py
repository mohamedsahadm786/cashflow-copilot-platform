"""Password reset by e-mail end to end (6.6d), the real app against Postgres + Redis, with a
recording mailer in place of Gmail:

- "Forgot password?": one answer for an existing, unknown, deactivated and SSO-only
  e-mail; who gets which e-mail (link, SSO notice, nothing); 3 per hour per account (A11),
  then silence; 20 per hour per IP (A10), then 429;
- the link: works once, not after 30 minutes, an older link dies when a newer one is issued;
- using it: the new password works and the old one doesn't, every refresh token and MCP
  grant ends, the L3 lock is cleared, audited, "your password was changed" sent;
- the tenant admin's "Send reset link" (own tenant only, active people only);
- platform staff: the same on /platform;
- the platform mailbox row: sealed under the platform context, the daily cap atomic.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.auth.lookups import find_password_reset
from cashflow.auth.passwords import hash_password
from cashflow.auth.tokens import hash_refresh_token
from cashflow.connectors.mail.gmail import GMAIL_SEND
from cashflow.db.enums import Role
from cashflow.onboarding import platform_mailbox as pm
from cashflow.onboarding.mailer import Mail
from cashflow.security.envelope import LocalKms
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
    sql,
)

pytestmark = pytest.mark.integration

PUBLIC = "https://app.example.test"
OLD_PW, NEW_PW = "the-old-password-123", "a-brand-new-password-456"
TABLES = ("password_resets", "mcp_grants", "refresh_tokens", "sso_identities", "users")


class Recorder:
    sends = True

    def __init__(self) -> None:
        self.mails: list[Mail] = []

    async def send(self, mail: Mail) -> bool:
        self.mails.append(mail)
        return True

    def to(self, address: str) -> list[Mail]:
        return [m for m in self.mails if m.to == address]


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


async def _clear_platform(app: FastAPI) -> None:
    async with app.state.sessionmaker() as s, s.begin():
        await s.execute(text("DELETE FROM platform_password_resets"))
        await s.execute(text("DELETE FROM platform_refresh_tokens"))
        await s.execute(text("DELETE FROM platform_users"))
        await s.execute(text("DELETE FROM platform_mailbox"))


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app(public_web_url=PUBLIC) as app:
        app.state.platform_mailer = Recorder()
        await _clear_platform(app)
        tenants: list[uuid.UUID] = []
        app.state.test_tenants = tenants
        yield app
        for tid in tenants:
            await drop_tenant(app, tid, TABLES)
        await _clear_platform(app)
    await r.flushdb()
    await r.aclose()


async def _company(app: FastAPI) -> tuple[uuid.UUID, str, dict[str, uuid.UUID]]:
    """A company with alice (password), sam (SSO only), gone (deactivated), admin."""
    tid, slug = uuid.uuid4(), f"rs-{uuid.uuid4().hex[:8]}"
    people: dict[str, uuid.UUID] = {}
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, 'Reset Co')"),
            {"i": tid, "s": slug},
        )
        for name, role, password, active in (
            ("alice", Role.ANALYST, OLD_PW, True),
            ("sam", Role.ANALYST, None, True),
            ("gone", Role.ANALYST, OLD_PW, False),
            ("admin", Role.TENANT_ADMIN, OLD_PW, True),
        ):
            people[name] = (
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role,"
                        " password_hash, is_active) VALUES (:t, :e, :n, :r, :h, :a)"
                        " RETURNING id"
                    ),
                    {
                        "t": tid,
                        "e": f"{name}@{slug}.example",
                        "n": name,
                        "r": role.value,
                        "h": hash_password(password) if password else None,
                        "a": active,
                    },
                )
            ).scalar_one()
    app.state.test_tenants.append(tid)
    return tid, slug, people


def _token(mail: Mail, platform: bool = False) -> str:
    marker = ("/platform" if platform else "") + "/reset-password#token="
    line = next(x for x in mail.text.splitlines() if marker in x)
    assert line.startswith(PUBLIC)
    return line.split("#token=", 1)[1]


async def _ask(c: Any, slug: str, email: str) -> tuple[int, str]:
    r = await c.post("/api/v1/password-reset/request", json={"tenant": slug, "email": email})
    return r.status_code, r.text


# ================================================================== the request


async def test_one_answer_for_everyone_and_the_right_mail_for_each(app: FastAPI) -> None:
    tid, slug, _ = await _company(app)
    mailer: Recorder = app.state.platform_mailer
    async with client(app) as c:
        answers = {
            await _ask(c, slug, f"{who}@{slug}.example")
            for who in ("alice", "sam", "gone", "nobody")
        }
        answers.add(await _ask(c, "no-such-company", f"alice@{slug}.example"))
    assert len(answers) == 1 and next(iter(answers))[0] == 202

    (link_mail,) = mailer.to(f"alice@{slug}.example")
    assert link_mail.kind == "password_reset" and "30 minutes" in link_mail.text
    (notice,) = mailer.to(f"sam@{slug}.example")
    assert notice.kind == "sso_only" and "#token=" not in notice.text
    assert mailer.to(f"gone@{slug}.example") == []
    assert len(mailer.mails) == 2

    # Only the hash is stored; the SSO-only and deactivated people get no link row.
    stored = await sql(app, tid, "SELECT token_hash FROM password_resets")
    assert stored != _token(link_mail) and len(str(stored)) == 64
    assert await sql(app, tid, "SELECT count(*) FROM password_resets") == 1
    results = await sql(
        app,
        tid,
        "SELECT string_agg(details->>'result', ',' ORDER BY seq) FROM audit_log"
        " WHERE action = 'user.password_reset_requested'",
    )
    assert sorted(str(results).split(",")) == ["link_issued", "refused_inactive", "sso_only_notice"]
    # Asking changes nothing about the account: the old password still signs in.
    async with client(app) as c:
        login = await c.post(
            "/api/v1/auth/login",
            json={"tenant": slug, "email": f"alice@{slug}.example", "password": OLD_PW},
        )
        assert login.status_code == 200


async def test_three_an_hour_per_account_then_silence(app: FastAPI) -> None:
    _, slug, _ = await _company(app)
    mailer: Recorder = app.state.platform_mailer
    async with client(app) as c:
        for _ in range(5):
            assert (await _ask(c, slug, f"alice@{slug}.example"))[0] == 202
    assert len(mailer.to(f"alice@{slug}.example")) == 3


async def test_twenty_an_hour_per_ip_then_429(app: FastAPI) -> None:
    _, slug, _ = await _company(app)
    async with client(app, ip="198.51.100.7") as c:
        codes = [(await _ask(c, slug, f"n{i}@{slug}.example"))[0] for i in range(21)]
    assert codes[:20] == [202] * 20 and codes[20] == 429
    async with client(app, ip="198.51.100.8") as c:  # another address is not affected
        assert (await _ask(c, slug, f"alice@{slug}.example"))[0] == 202


# ================================================================== the link


async def test_a_link_works_once_and_ends_every_session(app: FastAPI) -> None:
    tid, slug, people = await _company(app)
    mailer: Recorder = app.state.platform_mailer
    alice = people["alice"]
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text(
                "INSERT INTO mcp_grants (tenant_id, user_id, client_id, scopes, resource, role,"
                " app) VALUES (:t, :u, 'claude-ai', 'mcp:read', 'https://mcp.example/mcp',"
                " 'analyst', 'claude-ai')"
            ),
            {"t": tid, "u": alice},
        )
    async with client(app) as session:  # a live session of alice's, from before the reset
        r = await session.post(
            "/api/v1/auth/login",
            json={"tenant": slug, "email": f"alice@{slug}.example", "password": OLD_PW},
        )
        assert r.status_code == 200
        # Then L3 locks her (100 failures): a reset is how she gets back in.
        await sql(app, tid, "UPDATE users SET locked_at = now() WHERE id = :u RETURNING 1", u=alice)

        async with client(app) as c:
            await _ask(c, slug, f"alice@{slug}.example")
            token = _token(mailer.to(f"alice@{slug}.example")[-1])
            shown = await c.post("/api/v1/password-reset/inspect", json={"token": token})
            assert shown.json() == {"email": f"alice@{slug}.example", "where": "Reset Co"}
            weak = await c.post(
                "/api/v1/password-reset/complete", json={"token": token, "password": "short"}
            )
            assert weak.status_code == 422
            done = await c.post(
                "/api/v1/password-reset/complete", json={"token": token, "password": NEW_PW}
            )
            assert done.status_code == 200, done.text
            again = await c.post(
                "/api/v1/password-reset/complete", json={"token": token, "password": NEW_PW}
            )
            assert again.status_code == 410  # single use
            old = await c.post(
                "/api/v1/auth/login",
                json={"tenant": slug, "email": f"alice@{slug}.example", "password": OLD_PW},
            )
            assert old.status_code == 401
            new = await c.post(
                "/api/v1/auth/login",
                json={"tenant": slug, "email": f"alice@{slug}.example", "password": NEW_PW},
            )
            assert new.status_code == 200  # the L3 lock is gone

        # The session from before the reset can't refresh any more.
        assert (await session.post("/api/v1/auth/refresh")).status_code == 401

    assert await sql(app, tid, "SELECT revoked_reason FROM mcp_grants") == "password_reset"
    assert await sql(app, tid, "SELECT locked_at IS NULL FROM users WHERE id = :u", u=alice)
    assert mailer.mails[-1].kind == "password_changed"
    assert mailer.mails[-1].to == f"alice@{slug}.example"
    actions = str(await sql(app, tid, "SELECT string_agg(action, ',') FROM audit_log"))
    assert "user.password_reset" in actions.split(",")


async def test_expired_and_replaced_links_are_dead(app: FastAPI) -> None:
    tid, slug, _ = await _company(app)
    mailer: Recorder = app.state.platform_mailer
    email = f"alice@{slug}.example"
    async with client(app) as c:
        await _ask(c, slug, email)
        first = _token(mailer.to(email)[-1])
        await _ask(c, slug, email)
        second = _token(mailer.to(email)[-1])
        replaced = await c.post("/api/v1/password-reset/inspect", json={"token": first})
        assert replaced.status_code == 410  # a newer link revoked it
        assert (
            await sql(app, tid, "SELECT count(*) FROM password_resets WHERE revoked_at IS NULL")
            == 1
        )
        # 31 minutes later (created_at moves too: the CHECK keeps expires after created).
        await sql(
            app,
            tid,
            "UPDATE password_resets SET created_at = now() - interval '31 minutes',"
            " expires_at = now() - interval '1 minute' WHERE revoked_at IS NULL RETURNING 1",
        )
        expired = await c.post(
            "/api/v1/password-reset/complete", json={"token": second, "password": NEW_PW}
        )
        assert expired.status_code == 410
        unknown = await c.post("/api/v1/password-reset/inspect", json={"token": "n" * 43})
        assert unknown.status_code == 410


async def test_the_lookup_sees_the_row_the_app_role_cannot(app: FastAPI) -> None:
    """RLS: with no tenant set the app role sees no reset row; the SECURITY DEFINER lookup
    (through its lookup_definer policy, no BYPASSRLS) finds the id and tenant only."""
    tid, slug, _ = await _company(app)
    other, _, _ = await _company(app)
    mailer: Recorder = app.state.platform_mailer
    async with client(app) as c:
        await _ask(c, slug, f"alice@{slug}.example")
    token = _token(mailer.mails[-1])
    async with app.state.sessionmaker() as s, s.begin():
        assert await s.scalar(text("SELECT count(*) FROM password_resets")) == 0
    ref = await find_password_reset(app.state.sessionmaker, hash_refresh_token(token))
    assert ref is not None and ref.tenant_id == tid
    assert await sql(app, other, "SELECT count(*) FROM password_resets") == 0
    # A suspended company's links stop working at once.
    await sql(app, tid, "UPDATE tenants SET status = 'suspended' RETURNING 1")
    assert await find_password_reset(app.state.sessionmaker, hash_refresh_token(token)) is None
    await sql(app, tid, "UPDATE tenants SET status = 'active' RETURNING 1")


# ================================================================== the admin's button


async def test_the_admin_sends_a_link_to_their_own_people_only(app: FastAPI) -> None:
    tid, slug, people = await _company(app)
    _, _, other_people = await _company(app)
    mailer: Recorder = app.state.platform_mailer
    admin = bearer(app, people["admin"], tid, Role.TENANT_ADMIN)
    async with client(app) as c:
        r = await c.post(f"/api/v1/users/{people['alice']}/send-reset-link", headers=admin)
        assert r.json() == {"mail_sent": True, "kind": "reset"}
        assert "token" not in r.text
        r = await c.post(f"/api/v1/users/{people['sam']}/send-reset-link", headers=admin)
        assert r.json() == {"mail_sent": True, "kind": "sso_only"}
        r = await c.post(f"/api/v1/users/{people['gone']}/send-reset-link", headers=admin)
        assert r.status_code == 409
        r = await c.post(f"/api/v1/users/{other_people['alice']}/send-reset-link", headers=admin)
        assert r.status_code == 404  # another company's person: RLS says no such user
        for _ in range(2):
            await c.post(f"/api/v1/users/{people['alice']}/send-reset-link", headers=admin)
        limited = await c.post(f"/api/v1/users/{people['alice']}/send-reset-link", headers=admin)
        assert limited.status_code == 429  # A11: 3 an hour per account
    assert len(mailer.to(f"alice@{slug}.example")) == 3
    by = await sql(
        app,
        tid,
        "SELECT count(*) FROM audit_log WHERE action = 'user.password_reset_requested'"
        " AND actor_id = :a AND details->>'requested_by' = 'admin'",
        a=people["admin"],
    )
    assert by == 4  # alice x3 + sam (the deactivated one is refused before any row)


# ================================================================== platform staff


async def test_staff_reset_on_the_platform(app: FastAPI) -> None:
    mailer: Recorder = app.state.platform_mailer
    async with app.state.sessionmaker() as s, s.begin():
        await s.execute(
            text(
                "INSERT INTO platform_users (email, display_name, role, password_hash, locked_at)"
                " VALUES ('ops@cashflow.example', 'Ops', 'platform_admin', :h, now())"
            ),
            {"h": hash_password(OLD_PW)},
        )
    async with client(app) as c:
        for email in ("ops@cashflow.example", "nobody@cashflow.example"):
            r = await c.post("/api/v1/platform/password-reset/request", json={"email": email})
            assert r.status_code == 202
        (mail,) = mailer.mails
        token = _token(mail, platform=True)
        shown = await c.post("/api/v1/platform/password-reset/inspect", json={"token": token})
        assert shown.json()["email"] == "ops@cashflow.example"
        done = await c.post(
            "/api/v1/platform/password-reset/complete", json={"token": token, "password": NEW_PW}
        )
        assert done.status_code == 200
        again = await c.post(
            "/api/v1/platform/password-reset/complete", json={"token": token, "password": NEW_PW}
        )
        assert again.status_code == 410
        login = await c.post(
            "/api/v1/platform/auth/login",
            json={"email": "ops@cashflow.example", "password": NEW_PW},
        )
        assert login.status_code == 200  # the lock is cleared
    assert mailer.mails[-1].kind == "password_changed"
    async with app.state.sessionmaker() as s, s.begin():
        actions = (
            (await s.execute(text("SELECT action FROM platform_audit_log ORDER BY seq")))
            .scalars()
            .all()
        )
    assert "platform.password_reset" in actions


# ================================================================== the platform mailbox row


async def test_the_mailbox_is_sealed_and_the_cap_is_atomic(app: FastAPI) -> None:
    sm = app.state.sessionmaker
    kms = LocalKms(bytes(32))
    staff = uuid.uuid4()
    assert await pm.save_mailbox(
        sm, kms, address="sender@gmail.example", refresh_token="1//r1",  # noqa: S106  (a fake token)
        scopes=frozenset({GMAIL_SEND}), actor_id=staff,
    ) is False  # fmt: skip
    box = await pm.load_mailbox(sm)
    assert box is not None and box.address == "sender@gmail.example"
    assert pm.refresh_token_of(kms, box) == "1//r1"
    assert b"1//r1" not in box.sealed.ciphertext
    today = dt.date(2026, 12, 18)
    assert [await pm.reserve_send(sm, today, 2) for _ in range(3)] == [1, 2, None]
    assert await pm.reserve_send(sm, today + dt.timedelta(days=1), 2) == 1  # a new day
    # A reconnect replaces the one row.
    assert await pm.save_mailbox(
        sm, kms, address="other@gmail.example", refresh_token="1//r2",  # noqa: S106  (a fake token)
        scopes=frozenset({GMAIL_SEND}), actor_id=staff,
    ) is True  # fmt: skip
    async with sm() as s, s.begin():
        assert await s.scalar(text("SELECT count(*) FROM platform_mailbox")) == 1
        assert await s.scalar(text("SELECT sent_today FROM platform_mailbox")) == 0
    assert await pm.disconnect_mailbox(sm, kms, None, staff) == "other@gmail.example"
    assert await pm.load_mailbox(sm) is None
