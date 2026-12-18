"""Customer onboarding end to end (6.6c, ADR-043), the real app against Postgres + Redis.

- the platform console: the one-time setup, staff login, a company created through the API
  (tenant row, default limits, first admin invited, audit + outbox) that never sees another
  company's data, and a platform token that no tenant endpoint accepts;
- invitations: accepted once, refused after expiry, after a revoke and a second time;
- Settings -> Users: invite, role change and deactivation (the refresh token stops working),
  the last-admin guard;
- Settings -> Connections -> Odoo: test and save against a stub Odoo (httpx2 MockTransport),
  the API key sealed and never returned, the SSRF guard refusing a private address.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.auth.passwords import hash_password
from cashflow.config import WorkflowsBackend
from cashflow.db.enums import ActorType, Role
from cashflow.onboarding.invites import issue_invite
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

BOOT = "setup-token-" + "x" * 30
STAFF_EMAIL, STAFF_PW = "ops@cashflow.example", "a-long-staff-password-1"
ADMIN_PW = "a-long-admin-password-22"
PUBLIC = "https://app.example.test"
TABLES = (
    "user_invites",
    "refresh_tokens",
    "mcp_refresh_tokens",
    "mcp_auth_codes",
    "mcp_grants",
    "approval_limits",
    "outbox",
    "invoice_lines",
    "invoices",
    "customers",
    "connections",
    "users",
)


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


async def _clear_staff(app: FastAPI) -> None:
    async with app.state.sessionmaker() as s, s.begin():
        await s.execute(text("DELETE FROM platform_refresh_tokens"))
        await s.execute(text("DELETE FROM platform_users"))


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    # Inline workflows: no Temporal schedules are created (or needed) by these tests.
    async with running_app(
        platform_bootstrap_token=SecretStr(BOOT),
        public_web_url=PUBLIC,
        workflows_backend=WorkflowsBackend.INLINE,
    ) as app:
        await _clear_staff(app)
        tenants: list[uuid.UUID] = []
        app.state.test_tenants = tenants
        yield app
        for tid in tenants:
            await drop_tenant(app, tid, TABLES)
        await _clear_staff(app)
    await r.flushdb()
    await r.aclose()


async def _company_one(app: FastAPI) -> uuid.UUID:
    """An existing company with one customer and one invoice (the data #2 must never see)."""
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, 'Company One')"),
            {"i": tid, "s": f"one-{tid.hex[:8]}"},
        )
        cid = (
            await s.execute(
                text(
                    "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                    " payment_terms_days) VALUES (:t, 'C1', 'Cust', 'cust', 30) RETURNING id"
                ),
                {"t": tid},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO invoices (tenant_id, customer_id, erp_id, number, issue_date,"
                " due_date, total_amount, open_amount) VALUES (:t, :c, 'I1', 'INV-ONE-1',"
                " '2026-11-01', '2026-12-01', 500, 500)"
            ),
            {"t": tid, "c": cid},
        )
    app.state.test_tenants.append(tid)
    return tid


async def _staff_token(c: httpx2.AsyncClient) -> dict[str, str]:
    r = await c.post(
        "/api/v1/platform/setup",
        json={"token": BOOT, "email": STAFF_EMAIL, "display_name": "Ops", "password": STAFF_PW},
    )
    assert r.status_code == 201, r.text
    r = await c.post(
        "/api/v1/platform/auth/login", json={"email": STAFF_EMAIL, "password": STAFF_PW}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _create(
    app: FastAPI, c: httpx2.AsyncClient, staff: dict[str, str], slug: str, **extra: Any
) -> dict[str, Any]:
    body = {
        "name": "Harborline Trading LLC",
        "slug": slug,
        "base_currency": "AED",
        "residency_tier": "uae_managed",
        "admin_name": "Hana Admin",
        "admin_email": f"hana@{slug}.example",
    } | extra
    r = await c.post("/api/v1/platform/tenants", json=body, headers=staff)
    assert r.status_code == 201, r.text
    created: dict[str, Any] = r.json()
    app.state.test_tenants.append(uuid.UUID(created["tenant_id"]))
    return created


def _token_of(link: str) -> str:
    assert link.startswith(f"{PUBLIC}/invite#token=")
    return link.split("#token=", 1)[1]


# ================================================================== the platform console


async def test_company_two_is_created_and_isolated(app: FastAPI) -> None:
    one = await _company_one(app)
    slug = f"two-{uuid.uuid4().hex[:8]}"
    async with client(app) as c:
        assert (await c.get("/api/v1/platform/status")).json() == {"needs_setup": True}
        wrong = await c.post(
            "/api/v1/platform/setup",
            json={
                "token": "w" * 40,
                "email": STAFF_EMAIL,
                "display_name": "x",
                "password": STAFF_PW,
            },
        )
        assert wrong.status_code == 403
        staff = await _staff_token(c)
        # The setup is closed for good once a platform user exists, whatever the token.
        again = await c.post(
            "/api/v1/platform/setup",
            json={"token": BOOT, "email": "b@x.example", "display_name": "B", "password": STAFF_PW},
        )
        assert again.status_code == 403
        assert (await c.get("/api/v1/platform/status")).json() == {"needs_setup": False}

        # A platform token is not a tenant token: no tenant endpoint accepts it.
        for path in ("/api/v1/invoices", "/api/v1/me", "/api/v1/users", "/api/v1/dashboard"):
            assert (await c.get(path, headers=staff)).status_code == 401, path

        created = await _create(app, c, staff, slug)
        assert created["slug"] == slug and created["schedules"] == "pending"
        invite = created["invite"]
        assert invite["mail_sent"] is False and invite["role"] == "tenant_admin"
        token = _token_of(invite["invite_link"])

        listed = (await c.get("/api/v1/platform/tenants", headers=staff)).json()
        row = next(x for x in listed["companies"] if x["slug"] == slug)
        assert row["residency_tier"] == "uae_managed" and row["base_currency"] == "AED"
        assert set(row) == {
            "tenant_id", "slug", "name", "status", "residency_tier", "base_currency", "created_at"
        }  # fmt: skip
        taken = await c.post(
            "/api/v1/platform/tenants",
            json={"name": "X Co", "slug": slug, "admin_name": "X", "admin_email": "x@x.example"},
            headers=staff,
        )
        assert taken.status_code == 409 and taken.json()["type"].endswith("/slug-taken")

        shown = await c.post("/api/v1/invites/inspect", json={"token": token})
        assert shown.status_code == 200, shown.text
        assert shown.json()["company_name"] == "Harborline Trading LLC"
        assert shown.json()["email"] == f"hana@{slug}.example"
        weak = await c.post("/api/v1/invites/accept", json={"token": token, "password": "short"})
        assert weak.status_code == 422
        accepted = await c.post(
            "/api/v1/invites/accept", json={"token": token, "password": ADMIN_PW}
        )
        assert accepted.status_code == 200, accepted.text
        assert "__Secure-refresh" in accepted.headers["set-cookie"]
        admin = {"Authorization": f"Bearer {accepted.json()['access_token']}"}
        once = await c.post("/api/v1/invites/accept", json={"token": token, "password": ADMIN_PW})
        assert once.status_code == 410

        me = (await c.get("/api/v1/me", headers=admin)).json()
        assert me["role"] == "tenant_admin" and me["tenant_slug"] == slug
        # Company #2 sees none of company #1's invoices (RLS from its own token).
        page = (await c.get("/api/v1/invoices", headers=admin)).json()
        assert page["items"] == []
        checklist = (await c.get("/api/v1/onboarding/checklist", headers=admin)).json()
        assert checklist["show"] is True
        assert {i["key"]: i["done"] for i in checklist["items"]}["erp"] is False
        # The staff token still can't read company #2's data either.
        assert (await c.get("/api/v1/invoices", headers=staff)).status_code == 401

        # The first admin has joined: the platform can't re-invite into the company.
        again = await c.post(
            f"/api/v1/platform/tenants/{created['tenant_id']}/first-admin-invite", headers=staff
        )
        assert again.status_code == 409

    two = uuid.UUID(created["tenant_id"])
    assert await sql(app, one, "SELECT count(*) FROM invoices") == 1
    assert await sql(app, two, "SELECT count(*) FROM approval_limits") == 6
    assert (
        await sql(app, two, "SELECT count(*) FROM outbox WHERE event_type = 'tenant.created'") == 1
    )
    actions = await sql(app, two, "SELECT string_agg(action, ',' ORDER BY seq) FROM audit_log")
    assert str(actions).split(",")[:2] == ["user.invited", "tenant.created"]
    assert "user.invite_accepted" in str(actions)
    assert await sql(app, two, "SELECT residency_tier FROM tenants") == "uae_managed"


async def test_a_support_user_lists_but_cannot_create(app: FastAPI) -> None:
    async with client(app) as c:
        await _staff_token(c)
        async with app.state.sessionmaker() as s, s.begin():
            await s.execute(
                text(
                    "INSERT INTO platform_users (email, display_name, role, password_hash)"
                    " VALUES ('sup@cashflow.example', 'Sup', 'platform_support', :h)"
                ),
                {"h": hash_password(STAFF_PW)},
            )
        r = await c.post(
            "/api/v1/platform/auth/login",
            json={"email": "sup@cashflow.example", "password": STAFF_PW},
        )
        support = {"Authorization": f"Bearer {r.json()['access_token']}"}
        assert (await c.get("/api/v1/platform/tenants", headers=support)).status_code == 200
        refused = await c.post(
            "/api/v1/platform/tenants",
            json={"name": "Y Co", "slug": "y-co", "admin_name": "Y", "admin_email": "y@y.example"},
            headers=support,
        )
        assert refused.status_code == 403


async def test_a_tenant_token_is_refused_by_the_platform_api(app: FastAPI) -> None:
    one = await _company_one(app)
    async with client(app) as c:
        await _staff_token(c)
        tenant_admin = bearer(app, uuid.uuid4(), one, Role.TENANT_ADMIN)
        assert (await c.get("/api/v1/platform/tenants", headers=tenant_admin)).status_code == 401


# ================================================================== invitations


async def test_an_invitation_expires_and_a_revoked_one_is_dead(app: FastAPI) -> None:
    one = await _company_one(app)
    async with tenant_transaction(app.state.sessionmaker, one) as s:
        old = await issue_invite(
            s, one, email="late@one.example", role=Role.ANALYST, display_name=None,
            inviter_type=ActorType.SYSTEM, inviter_id=None, ttl=dt.timedelta(hours=72),
            now=dt.datetime.now(dt.UTC),
        )  # fmt: skip
        # Sent 80 hours ago: its 72 hours ended 8 hours ago (created_at moves too: the CHECK
        # keeps expires_at after created_at).
        await s.execute(
            text(
                "UPDATE user_invites SET created_at = now() - interval '80 hours',"
                " expires_at = now() - interval '8 hours' WHERE id = :i"
            ),
            {"i": old.invite_id},
        )
    async with client(app) as c:
        r = await c.post("/api/v1/invites/inspect", json={"token": old.token})
        assert r.status_code == 410  # 80 h ago + 72 h = expired 8 h ago
        r = await c.post("/api/v1/invites/accept", json={"token": old.token, "password": ADMIN_PW})
        assert r.status_code == 410
        unknown = await c.post("/api/v1/invites/inspect", json={"token": "n" * 43})
        assert unknown.status_code == 410

    admin_id = await _user(app, one, "admin@one.example", Role.TENANT_ADMIN, ADMIN_PW)
    headers = bearer(app, admin_id, one, Role.TENANT_ADMIN)
    async with client(app) as c:
        resent = await c.post(f"/api/v1/users/{old.user_id}/resend-invite", headers=headers)
        assert resent.status_code == 200, resent.text
        fresh = _token_of(resent.json()["invite_link"])
        revoked = await c.post(f"/api/v1/users/{old.user_id}/revoke-invite", headers=headers)
        assert revoked.status_code == 200
        r = await c.post("/api/v1/invites/accept", json={"token": fresh, "password": ADMIN_PW})
        assert r.status_code == 410
    assert await sql(app, one, "SELECT is_active FROM users WHERE id = :u", u=old.user_id) is False


async def _user(app: FastAPI, tid: uuid.UUID, email: str, role: Role, password: str) -> uuid.UUID:
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        uid: uuid.UUID = (
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role, password_hash)"
                    " VALUES (:t, :e, :e, :r, :h) RETURNING id"
                ),
                {"t": tid, "e": email, "r": role.value, "h": hash_password(password)},
            )
        ).scalar_one()
    return uid


# ================================================================== Settings -> Users


async def test_deactivating_a_user_ends_their_session_and_the_last_admin_stays(
    app: FastAPI,
) -> None:
    one = await _company_one(app)
    slug = await sql(app, one, "SELECT slug FROM tenants")
    admin_id = await _user(app, one, "admin@one.example", Role.TENANT_ADMIN, ADMIN_PW)
    priya = await _user(app, one, "priya@one.example", Role.ANALYST, ADMIN_PW)
    headers = bearer(app, admin_id, one, Role.TENANT_ADMIN)
    async with client(app) as c:
        login = await c.post(
            "/api/v1/auth/login",
            json={"tenant": slug, "email": "priya@one.example", "password": ADMIN_PW},
        )
        assert login.status_code == 200  # the client keeps priya's refresh cookie

        r = await c.patch(f"/api/v1/users/{priya}", json={"is_active": False}, headers=headers)
        assert r.status_code == 200 and r.json()["status"] == "deactivated"
        refused = await c.post("/api/v1/auth/refresh")
        assert refused.status_code == 401

        # The only tenant admin can't demote or deactivate themselves.
        for change in ({"role": "controller"}, {"is_active": False}):
            r = await c.patch(f"/api/v1/users/{admin_id}", json=change, headers=headers)
            assert r.status_code == 409 and r.json()["type"].endswith("/last-admin")

        r = await c.patch(f"/api/v1/users/{priya}", json={"is_active": True}, headers=headers)
        assert r.json()["status"] == "active"
        r = await c.patch(f"/api/v1/users/{priya}", json={"role": "controller"}, headers=headers)
        assert r.json()["role"] == "controller"

        analyst = bearer(app, priya, one, Role.ANALYST)
        assert (await c.get("/api/v1/users", headers=analyst)).status_code == 403
        listed = (await c.get("/api/v1/users", headers=headers)).json()
        assert {u["email"] for u in listed["users"]} == {"admin@one.example", "priya@one.example"}
        assert "platform_admin" not in listed["roles"]

        invited = await c.post(
            "/api/v1/users/invite",
            json={"email": "Noura@One.Example", "role": "viewer"},
            headers=headers,
        )
        assert invited.status_code == 201, invited.text
        assert invited.json()["email"] == "noura@one.example"
        twice = await c.post(
            "/api/v1/users/invite",
            json={"email": "noura@one.example", "role": "viewer"},
            headers=headers,
        )
        assert twice.status_code == 409
    actions = await sql(app, one, "SELECT string_agg(action, ',' ORDER BY seq) FROM audit_log")
    for action in ("user.deactivated", "user.reactivated", "user.role_changed", "user.invited"):
        assert action in str(actions)


# ================================================================== Settings -> Connections


def _stub_odoo(calls: list[str]) -> httpx2.MockTransport:
    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        assert request.headers["authorization"] == "bearer good-key-123"
        if request.headers["x-odoo-database"] != "harbor":
            return httpx2.Response(404, json={"name": "werkzeug.exceptions.NotFound"})
        path = request.url.path
        if path.endswith("/res.users/context_get"):
            return httpx2.Response(200, json={"uid": 7, "lang": "en_US"})
        if path.endswith("/res.users/search_read"):
            return httpx2.Response(200, json=[{"id": 7, "login": "cashflow-integration"}])
        return httpx2.Response(200, json=3)  # the two search_count rights checks

    return httpx2.MockTransport(handle)


async def test_odoo_is_tested_saved_sealed_and_never_shown(app: FastAPI) -> None:
    one = await _company_one(app)
    admin_id = await _user(app, one, "admin@one.example", Role.TENANT_ADMIN, ADMIN_PW)
    headers = bearer(app, admin_id, one, Role.TENANT_ADMIN)
    calls: list[str] = []
    app.state.odoo_transport = _stub_odoo(calls)

    async def public_dns(host: str, port: int) -> list[str]:
        return ["93.184.215.14"] if host == "erp.harbor.example" else ["10.0.3.7"]

    app.state.egress_resolver = public_dns
    good = {"url": "https://erp.harbor.example", "database": "harbor", "api_key": "good-key-123"}
    async with client(app) as c:
        wrong_db = await c.post(
            "/api/v1/connections/odoo/test", json=good | {"database": "nope"}, headers=headers
        )
        assert wrong_db.json()["code"] == "wrong_database"
        before = len(calls)
        inside = await c.post(
            "/api/v1/connections/odoo/test",
            json=good | {"url": "https://db.internal.example"},
            headers=headers,
        )
        assert inside.json()["code"] == "blocked_address"
        assert len(calls) == before  # refused before any request left
        ok = await c.post("/api/v1/connections/odoo/test", json=good, headers=headers)
        assert ok.json() == {
            "ok": True,
            "code": None,
            "message": "Connected as cashflow-integration",
            "connected_as": "cashflow-integration",
        }
        saved = await c.put("/api/v1/connections/odoo", json=good, headers=headers)
        assert saved.status_code == 200, saved.text
        listed = await c.get("/api/v1/connections", headers=headers)
        assert "good-key-123" not in listed.text
        (row,) = [r for r in listed.json()["connections"] if r["kind"] == "odoo"]
        assert row["connected_as"] == "cashflow-integration" and row["status"] == "active"
        gone = await c.delete("/api/v1/connections/odoo", headers=headers)
        assert gone.json()["disconnected"] == 1
    assert (
        await sql(app, one, "SELECT secret_ciphertext IS NULL FROM connections WHERE kind = 'odoo'")
        is True
    )
    stored = await sql(
        app, one, "SELECT count(*) FROM audit_log WHERE action = 'connection.connected'"
    )
    assert stored == 1
