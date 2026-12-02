"""SSO end to end (phase 2.7): the real app, Postgres and Redis, and fake Entra and Google
providers (tests/fake_idp.py) that sign real RS256 tokens and check PKCE themselves.

Tenant A signs in with Entra (its own directory, `a.example`). Tenant B signs in with Google
(`b.example`) and also lists A's Entra directory, with a user of the same email as one of A's:
so we can show that an identity linked in one of our tenants never opens another.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.auth.oidc import OidcClient
from cashflow.auth.sso import GOOGLE_ISSUER
from cashflow.tenancy.context import tenant_transaction
from tests.fake_idp import CLIENT_ID, CLIENT_SECRET, FakeIdp, Router
from tests.integration.helpers import (
    REDIS_TEST_URL,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
    sql,
)

pytestmark = pytest.mark.integration

WEB = "https://testserver"
START, CALLBACK = "/api/v1/auth/sso/{}/start", "/api/v1/auth/sso/callback"
REFRESH, ME = "/api/v1/auth/refresh", "/api/v1/me"
FLOW, REFRESH_COOKIE = "__Secure-sso-flow", "__Secure-refresh"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@dataclass
class World:
    a_slug: str
    a_id: uuid.UUID
    b_slug: str
    b_id: uuid.UUID
    tid: str  # A's Entra directory
    entra: FakeIdp
    google: FakeIdp


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    secret = {
        "oidc_entra_client_id": CLIENT_ID,
        "oidc_google_client_id": CLIENT_ID,
        "oidc_entra_client_secret": SecretStr(CLIENT_SECRET),
        "oidc_google_client_secret": SecretStr(CLIENT_SECRET),
        "sso_flow_key": SecretStr(base64.b64encode(secrets.token_bytes(32)).decode()),
        "public_web_url": WEB,
    }
    async with running_app(**secret) as app:
        yield app
    await r.flushdb()
    await r.aclose()


async def _tenant(
    app: FastAPI,
    slug: str,
    users: list[tuple[str, str, bool]],
    configs: list[tuple[str, str, list[str]]],
) -> uuid.UUID:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:id, :s, :s)"),
            {"id": tid, "s": slug},
        )
        for email, role, active in users:  # invited: no password, SSO only
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role, is_active)"
                    " VALUES (:t, :e, :e, :r, :a)"
                ),
                {"t": tid, "e": email, "r": role, "a": active},
            )
        for provider, issuer, domains in configs:
            await s.execute(
                text(
                    "INSERT INTO tenant_sso_config (tenant_id, provider, issuer,"
                    " allowed_email_domains) VALUES (:t, :p, :i, :d)"
                ),
                {"t": tid, "p": provider, "i": issuer, "d": domains},
            )
    return tid


@pytest.fixture
async def world(app: FastAPI) -> AsyncIterator[World]:
    tid = str(uuid.uuid4())
    entra = FakeIdp(f"https://login.microsoftonline.com/{tid}/v2.0")
    google = FakeIdp(GOOGLE_ISSUER)
    await app.state.oidc.aclose()
    app.state.oidc = OidcClient(httpx2.AsyncClient(transport=Router(entra, google).transport()))
    suffix = uuid.uuid4().hex[:8]
    a_slug, b_slug = f"a-{suffix}", f"b-{suffix}"
    a_id = await _tenant(
        app,
        a_slug,
        [("priya@a.example", "analyst", True), ("gone@a.example", "viewer", False)],
        [("entra", entra.issuer, ["a.example"])],
    )
    b_id = await _tenant(
        app,
        b_slug,
        [("sara@b.example", "controller", True), ("priya@a.example", "viewer", True)],
        [("google", GOOGLE_ISSUER, ["b.example"]), ("entra", entra.issuer, ["a.example"])],
    )
    yield World(a_slug, a_id, b_slug, b_id, tid, entra, google)
    for t in (a_id, b_id):
        await drop_tenant(
            app, t, ("sso_identities", "tenant_sso_config", "refresh_tokens", "users")
        )


async def _sso(
    c: httpx2.AsyncClient, idp: FakeIdp, slug: str, provider: str, claims: dict[str, Any]
) -> httpx2.Response:
    """Start → the provider (the user signs in) → our callback."""
    start = await c.get(START.format(provider), params={"tenant": slug})
    assert start.status_code == 302, start.text
    code, state = idp.authorize(start.headers["location"], claims)
    return await c.get(CALLBACK, params={"code": code, "state": state})


def _error(r: httpx2.Response) -> str:
    assert r.status_code == 303, r.text
    location = r.headers["location"]
    assert location.startswith(f"{WEB}/login?sso_error="), location
    assert REFRESH_COOKIE not in r.headers.get("set-cookie", "")
    return location.rsplit("=", 1)[1]


async def _refused(app: FastAPI, tenant: uuid.UUID) -> list[str]:
    reasons = await sql(
        app,
        tenant,
        "SELECT coalesce(array_agg(details->>'reason' ORDER BY seq),"
        " '{}') FROM audit_log WHERE action = 'user.sso_refused'",
    )
    assert isinstance(reasons, list)
    return reasons


# ================================================================== the happy path


async def test_first_login_links_by_invitation_then_by_oid_only(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        start = await c.get(START.format("entra"), params={"tenant": world.a_slug})
        assert start.status_code == 302
        flow = start.headers["set-cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/api/v1/auth/sso", "Max-Age=600"):
            assert part in flow, flow
        assert start.headers["location"].startswith(f"{world.entra.issuer}/authorize?")

        code, state = world.entra.authorize(
            start.headers["location"],
            {"tid": world.tid, "oid": "oid-priya", "preferred_username": "Priya@A.example"},
        )
        done = await c.get(CALLBACK, params={"code": code, "state": state})
        assert done.status_code == 303, done.text
        assert done.headers["location"] == f"{WEB}/"  # no token in any URL
        cookies = done.headers.get_list("set-cookie")
        assert any(h.startswith(f"{REFRESH_COOKIE}=") and "SameSite=strict" in h for h in cookies)
        assert any(h.startswith(f"{FLOW}=") and "Max-Age=0" in h for h in cookies)  # used up

        token = (await c.post(REFRESH)).json()["access_token"]  # the web app's next step
        me = (await c.get(ME, headers={"Authorization": f"Bearer {token}"})).json()
        assert (me["email"], me["role"], me["tenant_slug"]) == (
            "priya@a.example",
            "analyst",
            world.a_slug,
        )

        # Next time the directory's admin has renamed her: she is still found, by oid.
        again = await _sso(
            c,
            world.entra,
            world.a_slug,
            "entra",
            {"tid": world.tid, "oid": "oid-priya", "preferred_username": "priya.renamed@a.example"},
        )
        assert again.status_code == 303 and again.headers["location"] == f"{WEB}/"

    assert await sql(app, world.a_id, "SELECT subject FROM sso_identities") == "oid-priya"
    assert (
        await sql(
            app, world.a_id, "SELECT count(*) FROM audit_log WHERE action = 'user.sso_linked'"
        )
        == 1
    )
    assert (
        await sql(
            app,
            world.a_id,
            "SELECT count(*) FROM audit_log WHERE action = 'user.login'"
            " AND details->>'method' = 'sso' AND details->>'provider' = 'entra'",
        )
        == 2
    )


# ================================================================== who may not come in


async def test_each_refusal_is_one_generic_answer_and_an_audit_reason(
    app: FastAPI, world: World
) -> None:
    cases = [
        (
            {"tid": str(uuid.uuid4()), "oid": "o1", "preferred_username": "priya@a.example"},
            "entra_other_directory",
        ),
        (
            {"tid": world.tid, "oid": "o2", "preferred_username": "stranger@a.example"},
            "not_invited",
        ),
        (
            {"tid": world.tid, "oid": "o3", "preferred_username": "priya@evil.example"},
            "email_domain_not_allowed",
        ),
        ({"tid": world.tid, "oid": "o4", "preferred_username": "gone@a.example"}, "user_inactive"),
        ({"tid": world.tid, "oid": "o5"}, "email_domain_not_allowed"),  # no email at all
    ]
    async with client(app) as c:
        for claims, _ in cases:
            assert (
                _error(await _sso(c, world.entra, world.a_slug, "entra", claims)) == "not_allowed"
            )
    assert await _refused(app, world.a_id) == [reason for _, reason in cases]
    assert await sql(app, world.a_id, "SELECT count(*) FROM sso_identities") == 0


async def test_an_identity_linked_in_one_tenant_never_opens_another(
    app: FastAPI, world: World
) -> None:
    priya = {"tid": world.tid, "oid": "oid-priya", "preferred_username": "priya@a.example"}
    async with client(app) as c:
        assert (await _sso(c, world.entra, world.a_slug, "entra", priya)).status_code == 303
        # Same directory, same email, also invited in B: still refused there.
        assert _error(await _sso(c, world.entra, world.b_slug, "entra", priya)) == "not_allowed"
    assert await _refused(app, world.b_id) == ["identity_of_another_tenant"]


async def test_google_lets_in_only_verified_workspace_accounts(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        personal = {"sub": "g-1", "email": "sara@b.example", "email_verified": True}  # no hd
        unverified = personal | {"sub": "g-2", "hd": "b.example", "email_verified": False}
        for claims in (personal, unverified):
            assert (
                _error(await _sso(c, world.google, world.b_slug, "google", claims)) == "not_allowed"
            )
        good = personal | {"sub": "g-3", "hd": "b.example"}
        start = await c.get(START.format("google"), params={"tenant": world.b_slug})
        assert "hd=b.example" in start.headers["location"]  # the account-picker hint
        code, state = world.google.authorize(start.headers["location"], good)
        assert (await c.get(CALLBACK, params={"code": code, "state": state})).headers[
            "location"
        ] == f"{WEB}/"
    assert await _refused(app, world.b_id) == [
        "google_not_workspace_domain",
        "google_email_not_verified",
    ]
    assert (
        await sql(app, world.b_id, "SELECT issuer || ' ' || subject FROM sso_identities")
        == f"{GOOGLE_ISSUER} g-3"
    )


# ================================================================== the protocol's defences


async def test_state_cookie_cancel_and_replay(app: FastAPI, world: World) -> None:
    priya = {"tid": world.tid, "oid": "oid-priya", "preferred_username": "priya@a.example"}
    async with client(app) as c:
        start = await c.get(START.format("entra"), params={"tenant": world.a_slug})
        code, _ = world.entra.authorize(start.headers["location"], priya)
        # Login CSRF: an answer for a login this browser didn't start.
        assert _error(await c.get(CALLBACK, params={"code": code, "state": "theirs"})) == "failed"

        start = await c.get(START.format("entra"), params={"tenant": world.a_slug})
        assert (
            _error(await c.get(CALLBACK, params={"error": "access_denied", "state": "x"}))
            == "cancelled"
        )

        start = await c.get(START.format("entra"), params={"tenant": world.a_slug})
        code, state = world.entra.authorize(start.headers["location"], priya)
        assert (await c.get(CALLBACK, params={"code": code, "state": state})).status_code == 303
        # The same code again, inside a fresh login: the provider says no (one use only).
        start = await c.get(START.format("entra"), params={"tenant": world.a_slug})
        _, state = world.entra.authorize(start.headers["location"], priya)
        assert _error(await c.get(CALLBACK, params={"code": code, "state": state})) == "failed"

    async with client(app) as stranger:  # no login cookie at all (or it expired)
        assert _error(await stranger.get(CALLBACK, params={"code": "c", "state": "s"})) == "expired"


async def test_sign_in_returns_to_the_consent_page_and_never_off_site(
    app: FastAPI, world: World
) -> None:
    """Demo 4 finding 1: an MCP client's consent page → SSO → back on that consent page
    (not the dashboard). `next` rides in the sealed flow cookie; anything but one of our own
    relative paths is dropped, so a crafted link can't send the browser off-site."""
    priya = {"tid": world.tid, "oid": "oid-priya", "preferred_username": "priya@a.example"}
    consent = "/oauth/consent?request=sealed-abc"

    async def finish(next_path: str) -> httpx2.Response:
        async with client(app) as c:
            start = await c.get(
                START.format("entra"), params={"tenant": world.a_slug, "next": next_path}
            )
            assert start.status_code == 302, start.text
            assert "next" not in start.headers["location"]  # never sent to the provider
            code, state = world.entra.authorize(start.headers["location"], priya)
            return await c.get(CALLBACK, params={"code": code, "state": state})

    done = await finish(consent)
    assert done.status_code == 303, done.text
    assert done.headers["location"] == f"{WEB}{consent}"

    for evil in (
        "https://evil.example/",
        "//evil.example/oauth/consent",
        "/\\evil.example",
        "/%2F%2Fevil.example",
        "/login",
    ):
        done = await finish(evil)
        assert done.status_code == 303, done.text
        assert done.headers["location"] == f"{WEB}/", evil  # the default landing, not evil

    # A refusal still remembers where to come back to (the next try returns there).
    async with client(app) as c:
        r = await c.get(START.format("google"), params={"tenant": world.a_slug, "next": consent})
        assert r.headers["location"].startswith(f"{WEB}/login?sso_error=unavailable&next=")
        assert "%2Foauth%2Fconsent%3Frequest%3Dsealed-abc" in r.headers["location"]
        r = await c.get(
            START.format("google"), params={"tenant": world.a_slug, "next": "//evil.example"}
        )
        assert r.headers["location"] == f"{WEB}/login?sso_error=unavailable"


async def test_unknown_company_or_provider_says_unavailable(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        for provider, slug in (("entra", "no-such-company"), ("google", world.a_slug)):
            r = await c.get(START.format(provider), params={"tenant": slug})
            assert _error(r) == "unavailable"
            assert (
                FLOW not in r.headers.get("set-cookie", "")
                or "Max-Age=0" in r.headers["set-cookie"]
            )
        assert (
            await c.get(START.format("okta"), params={"tenant": world.a_slug})
        ).status_code == 422


async def test_the_operator_tool_sets_up_a_tenant_for_sso(app: FastAPI, world: World) -> None:
    from cashflow.auth.sso_admin import configure_sso, invite_user
    from cashflow.db.enums import Role, SsoProvider

    slug = f"c-{uuid.uuid4().hex[:8]}"
    c_id = await _tenant(app, slug, [], [])
    sm = app.state.sessionmaker
    await configure_sso(sm, c_id, SsoProvider.ENTRA, world.tid.upper(), [" C.Example "])
    await configure_sso(sm, c_id, SsoProvider.ENTRA, world.tid, ["c.example"])  # idempotent
    await invite_user(sm, c_id, "Noor@C.example", Role.CONTROLLER, "Noor")
    try:
        async with client(app) as c:
            r = await _sso(
                c,
                world.entra,
                slug,
                "entra",
                {"tid": world.tid, "oid": "oid-noor", "email": "noor@c.example"},
            )
            assert r.headers["location"] == f"{WEB}/"
        assert await sql(app, c_id, "SELECT count(*) FROM tenant_sso_config") == 1
        assert (
            await sql(app, c_id, "SELECT role FROM users WHERE email = 'noor@c.example'")
            == "controller"
        )
        assert (
            await sql(
                app,
                c_id,
                "SELECT count(*) FROM audit_log WHERE action IN ('sso.configured', 'user.invited')",
            )
            == 3
        )
    finally:
        await drop_tenant(
            app, c_id, ("sso_identities", "tenant_sso_config", "refresh_tokens", "users")
        )
