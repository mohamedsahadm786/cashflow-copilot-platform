"""Staff MFA end to end (P3-22a, ADR-045), the real app against Postgres + Redis.

- the bootstrap: the first admin's setup gives only an MFA pending token; enrolment shows the
  secret once (sealed in the database), a restart replaces it, a first code saves it and opens
  the session;
- sign-in: a password gives only the pending token, which opens nothing else; a code opens the
  session; the same 30-second step is never accepted twice;
- 5 wrong codes lock that person's MFA for 15 minutes (even the right code waits), audited;
- a recovery code works once;
- a platform admin resets another staff member's MFA (their session ends, they enrol again),
  never their own; support can't;
- a company user's sign-in is unchanged (no MFA step).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator

import httpx2
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.auth import totp
from cashflow.auth.passwords import hash_password
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    client,
    drop_tenant,
    migrate_test_db,
    next_mfa_step,
    running_app,
    staff_secrets,
    staff_sign_in,
)

pytestmark = pytest.mark.integration

BOOT = "setup-token-" + "m" * 30
ADMIN_EMAIL, PW = "ops@cashflow.example", "a-long-staff-password-1"
SUPPORT_EMAIL = "sup@cashflow.example"
SETUP = {"token": BOOT, "email": ADMIN_EMAIL, "display_name": "Ops", "password": PW}


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


async def _clear_staff(app: FastAPI) -> None:
    async with app.state.sessionmaker() as s, s.begin():
        await s.execute(text("DELETE FROM platform_refresh_tokens"))
        await s.execute(text("DELETE FROM platform_users"))  # MFA rows and codes cascade


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app(platform_bootstrap_token=SecretStr(BOOT)) as app:
        await _clear_staff(app)
        tenants: list[uuid.UUID] = []
        app.state.test_tenants = tenants
        yield app
        for tid in tenants:
            await drop_tenant(app, tid, ("refresh_tokens", "users"))
        await _clear_staff(app)
    await r.flushdb()
    await r.aclose()


async def _one(app: FastAPI, statement: str, **params: object) -> object:
    async with app.state.sessionmaker() as s, s.begin():
        return (await s.execute(text(statement), params)).scalar_one()


async def _actions(app: FastAPI, email: str) -> list[str]:
    async with app.state.sessionmaker() as s, s.begin():
        rows = await s.execute(
            text(
                "SELECT a.action FROM platform_audit_log a JOIN platform_users u"
                " ON a.subject_id = u.id::text WHERE u.email = :e ORDER BY a.seq"
            ),
            {"e": email},
        )
        return list(rows.scalars().all())


async def _login(c: httpx2.AsyncClient, email: str = ADMIN_EMAIL) -> dict[str, object]:
    r = await c.post("/api/v1/platform/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    body: dict[str, object] = r.json()
    return body


async def _enrolled_admin(app: FastAPI, c: httpx2.AsyncClient) -> dict[str, str]:
    r = await c.post("/api/v1/platform/setup", json=SETUP)
    assert r.status_code == 201, r.text
    return await staff_sign_in(app, c, ADMIN_EMAIL, challenge=r.json()["challenge"])


def _code(app: FastAPI, email: str = ADMIN_EMAIL) -> str:
    return totp.totp(staff_secrets(app)[email], next_mfa_step(app).timestamp())


# ================================================================== the bootstrap


async def test_the_first_admin_enrols_before_any_session(app: FastAPI) -> None:
    async with client(app) as c:
        r = await c.post("/api/v1/platform/setup", json=SETUP)
        assert r.status_code == 201, r.text
        assert "access_token" not in r.json() and "set-cookie" not in r.headers
        challenge = r.json()["challenge"]
        assert challenge["next_step"] == "enrol" and challenge["expires_in"] == 300
        pending = challenge["mfa_token"]
        # The pending token opens nothing but the MFA steps.
        bearer_pending = {"Authorization": f"Bearer {pending}"}
        assert (await c.get("/api/v1/platform/me", headers=bearer_pending)).status_code == 401
        assert (await c.get("/api/v1/platform/tenants", headers=bearer_pending)).status_code == 401

        first = await c.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": pending})
        assert first.status_code == 200, first.text
        old_secret = totp.from_base32(first.json()["secret"])
        # A restart (a reload of the page) replaces the secret and the codes.
        again = await c.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": pending})
        body = again.json()
        secret_b32 = body["secret"]
        secret = totp.from_base32(secret_b32)
        assert secret != old_secret and len(body["recovery_codes"]) == 10
        assert body["otpauth_uri"] == (
            f"otpauth://totp/Cashflow%20Copilot:{ADMIN_EMAIL}?secret={secret_b32}"
            "&issuer=Cashflow%20Copilot&algorithm=SHA1&digits=6&period=30"
        )
        # Sealed, never plain; the codes only as Argon2id hashes; nothing usable yet.
        ciphertext = await _one(app, "SELECT secret_ciphertext FROM platform_user_mfa")
        assert isinstance(ciphertext, bytes) and secret_b32.encode() not in ciphertext
        assert await _one(app, "SELECT enrolled_at FROM platform_user_mfa") is None
        hashes = await _one(
            app, "SELECT string_agg(code_hash, ' ') FROM platform_mfa_recovery_codes"
        )
        assert str(hashes).count("$argon2id$") == 10
        assert all(code not in str(hashes) for code in body["recovery_codes"])

        t = next_mfa_step(app).timestamp()
        stale = await c.post(
            "/api/v1/platform/auth/mfa/enrol/confirm",
            json={"mfa_token": pending, "code": totp.totp(old_secret, t)},
        )
        assert stale.status_code == 401  # the replaced secret is dead
        done = await c.post(
            "/api/v1/platform/auth/mfa/enrol/confirm",
            json={"mfa_token": pending, "code": totp.totp(secret, t)},
        )
        assert done.status_code == 200, done.text
        assert "__Secure-platform-refresh" in done.headers["set-cookie"]
        staff = {"Authorization": f"Bearer {done.json()['access_token']}"}
        assert (await c.get("/api/v1/platform/me", headers=staff)).json()["email"] == ADMIN_EMAIL
        # Enrolled: a second enrolment is refused (only an admin's reset starts over).
        refused = await c.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": pending})
        assert refused.status_code == 409
    assert await _actions(app, ADMIN_EMAIL) == [
        "platform.bootstrap",
        "platform.mfa_enrol_started",
        "platform.mfa_enrol_started",
        "platform.mfa_failed",
        "platform.mfa_enrolled",
        "platform.login",
    ]


# ================================================================== sign-in


async def test_a_password_alone_gives_only_the_pending_token(app: FastAPI) -> None:
    async with client(app) as c:
        await _enrolled_admin(app, c)
        r = await c.post("/api/v1/platform/auth/login", json={"email": ADMIN_EMAIL, "password": PW})
        assert r.status_code == 200
        assert set(r.json()) == {"mfa_token", "next_step", "expires_in"}
        assert r.json()["next_step"] == "verify" and "set-cookie" not in r.headers
        pending = r.json()["mfa_token"]
        assert (
            await c.get("/api/v1/platform/me", headers={"Authorization": f"Bearer {pending}"})
        ).status_code == 401

        code = _code(app)
        ok = await c.post(
            "/api/v1/platform/auth/mfa/verify", json={"mfa_token": pending, "code": code}
        )
        assert ok.status_code == 200, ok.text
        # The same code (the same 30-second step) never works twice, even with a new password.
        second = (await _login(c))["mfa_token"]
        replay = await c.post(
            "/api/v1/platform/auth/mfa/verify", json={"mfa_token": second, "code": code}
        )
        assert replay.status_code == 401 and replay.json()["type"].endswith("/invalid-code")
        fresh = await c.post(
            "/api/v1/platform/auth/mfa/verify", json={"mfa_token": second, "code": _code(app)}
        )
        assert fresh.status_code == 200
    details = await _one(
        app,
        "SELECT details->>'mfa' FROM platform_audit_log WHERE action = 'platform.login'"
        " ORDER BY seq DESC LIMIT 1",
    )
    assert details == "totp"


async def test_five_wrong_codes_lock_for_fifteen_minutes(app: FastAPI) -> None:
    async with client(app) as c:
        await _enrolled_admin(app, c)
        pending = (await _login(c))["mfa_token"]
        right = _code(app)
        step = totp.step_at(app.state.test_mfa_time.timestamp())
        window = {totp.hotp(staff_secrets(app)[ADMIN_EMAIL], step + k) for k in (-1, 0, 1)}
        wrong = next(c for c in ("000000", "111111", "222222", "333333") if c not in window)
        answers = []
        for _ in range(5):
            r = await c.post(
                "/api/v1/platform/auth/mfa/verify", json={"mfa_token": pending, "code": wrong}
            )
            answers.append(r.status_code)
        assert answers == [401, 401, 401, 401, 429]
        assert r.headers["retry-after"] == "900"
        # Locked: even the right code waits, and nothing more is counted.
        locked = await c.post(
            "/api/v1/platform/auth/mfa/verify", json={"mfa_token": pending, "code": right}
        )
        assert locked.status_code == 429 and locked.json()["type"].endswith("/mfa-locked")
        recovery = await c.post(
            "/api/v1/platform/auth/mfa/recover", json={"mfa_token": pending, "code": "x"}
        )
        assert recovery.status_code == 429
        # 15 minutes later (the injected clock): a new code works.
        later = app.state.test_mfa_time + dt.timedelta(minutes=15)
        app.state.test_mfa_time = later
        app.state.platform_mfa.clock = lambda: later
        fresh = (await _login(c))["mfa_token"]
        ok = await c.post(
            "/api/v1/platform/auth/mfa/verify", json={"mfa_token": fresh, "code": _code(app)}
        )
        assert ok.status_code == 200, ok.text
    actions = await _actions(app, ADMIN_EMAIL)
    assert actions.count("platform.mfa_failed") == 5 and actions.count("platform.mfa_locked") == 1
    assert await _one(app, "SELECT failed_count FROM platform_user_mfa") == 0


async def test_a_recovery_code_works_once(app: FastAPI) -> None:
    async with client(app) as c:
        r = await c.post("/api/v1/platform/setup", json=SETUP)
        pending = r.json()["challenge"]["mfa_token"]
        enrol = (
            await c.post("/api/v1/platform/auth/mfa/enrol/start", json={"mfa_token": pending})
        ).json()
        staff_secrets(app)[ADMIN_EMAIL] = totp.from_base32(enrol["secret"])
        done = await c.post(
            "/api/v1/platform/auth/mfa/enrol/confirm",
            json={"mfa_token": pending, "code": _code(app)},
        )
        assert done.status_code == 200
        code = enrol["recovery_codes"][3]

        pending = (await _login(c))["mfa_token"]
        typed = code.lower().replace("-", " ")  # read however it is typed
        used = await c.post(
            "/api/v1/platform/auth/mfa/recover", json={"mfa_token": pending, "code": typed}
        )
        assert used.status_code == 200, used.text
        pending = (await _login(c))["mfa_token"]
        again = await c.post(
            "/api/v1/platform/auth/mfa/recover", json={"mfa_token": pending, "code": code}
        )
        assert again.status_code == 401
        other = await c.post(
            "/api/v1/platform/auth/mfa/recover",
            json={"mfa_token": pending, "code": enrol["recovery_codes"][4]},
        )
        assert other.status_code == 200
    assert (
        await _one(
            app, "SELECT count(*) FROM platform_mfa_recovery_codes WHERE used_at IS NOT NULL"
        )
        == 2
    )
    left = await _one(
        app,
        "SELECT string_agg(details->>'codes_left', ',' ORDER BY seq) FROM platform_audit_log"
        " WHERE action = 'platform.mfa_recovery_code_used'",
    )
    assert str(left).endswith("9,8")


# ================================================================== the admin reset


async def test_an_admin_resets_another_staff_members_mfa(app: FastAPI) -> None:
    async with client(app) as c, client(app, ip="203.0.113.20") as sc:
        admin = await _enrolled_admin(app, c)
        async with app.state.sessionmaker() as s, s.begin():
            await s.execute(
                text(
                    "INSERT INTO platform_users (email, display_name, role, password_hash)"
                    " VALUES (:e, 'Sup', 'platform_support', :h)"
                ),
                {"e": SUPPORT_EMAIL, "h": hash_password(PW)},
            )
        support = await staff_sign_in(app, sc, SUPPORT_EMAIL, PW)
        listed = (await c.get("/api/v1/platform/staff", headers=admin)).json()["staff"]
        assert {r["email"]: r["mfa"] for r in listed} == {
            ADMIN_EMAIL: "enrolled",
            SUPPORT_EMAIL: "enrolled",
        }
        ids = {r["email"]: r["user_id"] for r in listed}
        # Support can't list or reset; nobody resets their own.
        assert (await sc.get("/api/v1/platform/staff", headers=support)).status_code == 403
        assert (
            await sc.post(f"/api/v1/platform/staff/{ids[ADMIN_EMAIL]}/mfa-reset", headers=support)
        ).status_code == 403
        own = await c.post(f"/api/v1/platform/staff/{ids[ADMIN_EMAIL]}/mfa-reset", headers=admin)
        assert own.status_code == 409 and own.json()["type"].endswith("/own-mfa")
        missing = await c.post(f"/api/v1/platform/staff/{uuid.uuid4()}/mfa-reset", headers=admin)
        assert missing.status_code == 404

        r = await c.post(f"/api/v1/platform/staff/{ids[SUPPORT_EMAIL]}/mfa-reset", headers=admin)
        assert r.status_code == 200 and r.json() == {"was_enrolled": True}
        # Their session ends, and the next sign-in enrols a new app.
        assert (await sc.post("/api/v1/platform/auth/refresh")).status_code == 401
        assert (await _login(sc, SUPPORT_EMAIL))["next_step"] == "enrol"
        old = staff_secrets(app).pop(SUPPORT_EMAIL)
        await staff_sign_in(app, sc, SUPPORT_EMAIL, PW)
        assert staff_secrets(app)[SUPPORT_EMAIL] != old
        listed = (await c.get("/api/v1/platform/staff", headers=admin)).json()["staff"]
        assert {r["email"]: r["mfa"] for r in listed}[SUPPORT_EMAIL] == "enrolled"
    assert "platform.mfa_reset" in await _actions(app, SUPPORT_EMAIL)
    actor = await _one(
        app,
        "SELECT actor_id::text FROM platform_audit_log WHERE action = 'platform.mfa_reset'"
        " ORDER BY seq DESC LIMIT 1",
    )
    assert actor == ids[ADMIN_EMAIL]


# ================================================================== company users


async def test_a_company_users_sign_in_is_unchanged(app: FastAPI) -> None:
    tid = uuid.uuid4()
    slug = f"mfa-{tid.hex[:8]}"
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, 'MFA Co')"),
            {"i": tid, "s": slug},
        )
        await s.execute(
            text(
                "INSERT INTO users (tenant_id, email, display_name, role, password_hash)"
                " VALUES (:t, 'ana@mfa.example', 'Ana', 'analyst', :h)"
            ),
            {"t": tid, "h": hash_password(PW)},
        )
    app.state.test_tenants.append(tid)
    async with client(app) as c:
        r = await c.post(
            "/api/v1/auth/login", json={"tenant": slug, "email": "ana@mfa.example", "password": PW}
        )
        assert r.status_code == 200, r.text
        assert "access_token" in r.json() and "mfa_token" not in r.json()
        me = await c.get(
            "/api/v1/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}
        )
        assert me.status_code == 200 and me.json()["email"] == "ana@mfa.example"
