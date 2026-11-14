"""Login, refresh, logout and the login limits, end to end (docs/BLUEPRINT.md 12.1, 12.3).

The real app (create_app + its lifespan) against Postgres (`cashflow_test`, as the app role)
and Redis (database 15, emptied before and after each test). Each test gets two fresh
tenants: A has Priya (analyst), Omar (controller) and a deactivated user; B has a
*different* Priya with the *same email* and another password.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx2
import jwt
import pytest
from alembic import command
from alembic.config import Config
from argon2 import PasswordHasher
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.engine import make_url

from cashflow.auth.login_limits import (
    ACCOUNT_FAILURES,
    LimiterUnavailableError,
    LoginLimiter,
    account_key,
)
from cashflow.auth.passwords import hash_password
from cashflow.config import MigratorSettings, Settings, load_settings
from cashflow.main import create_app
from cashflow.tenancy.context import tenant_transaction

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
REDIS_TEST_URL = "redis://localhost:6379/15"
EMAIL = "priya@example.ae"
PW_A, PW_B = "priya-in-tenant-a-pass", "priya-in-tenant-b-pass"
WRONG = "not-the-right-password"
PW_OMAR, PW_INACTIVE = "omar-the-controller-pw", "inactive-user-password"
LOGIN = "/api/v1/auth/login"
REFRESH, LOGOUT, ME = "/api/v1/auth/refresh", "/api/v1/auth/logout", "/api/v1/me"
COOKIE = "__Secure-refresh"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    url = make_url(MigratorSettings().database_migrator_url.get_secret_value())  # type: ignore[call-arg]
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["database_url"] = url.set(database=f"{url.database}_test").render_as_string(
        hide_password=False
    )
    cfg.attributes["skip_logging"] = True
    command.upgrade(cfg, "head")


def _test_settings(**update: object) -> Settings:
    base = load_settings()
    url = make_url(base.database_url.get_secret_value())
    url = url.set(database=f"{url.database}_test")
    values = {
        "database_url": SecretStr(url.render_as_string(hide_password=False)),
        "redis_url": SecretStr(REDIS_TEST_URL),
    } | update
    return base.model_copy(update=values)


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def app(redis: Redis) -> AsyncIterator[FastAPI]:
    app = create_app(_test_settings())
    async with app.router.lifespan_context(app):
        yield app


def client(app: FastAPI, ip: str = "203.0.113.10") -> httpx2.AsyncClient:
    # https: the refresh cookie is Secure, so the client only sends it over https.
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app, client=(ip, 50000)), base_url="https://testserver"
    )


@dataclass
class World:
    a_id: uuid.UUID
    a_slug: str
    b_id: uuid.UUID
    b_slug: str
    priya_a: uuid.UUID
    priya_b: uuid.UUID


async def _add_tenant(
    app: FastAPI, slug: str, users: list[tuple[str, str, str, bool]]
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    tid = uuid.uuid4()
    ids = []
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:id, :slug, :slug)"),
            {"id": tid, "slug": slug},
        )
        for email, role, password, active in users:
            ids.append(
                (
                    await s.execute(
                        text(
                            "INSERT INTO users (tenant_id, email, display_name, role,"
                            " password_hash, is_active) VALUES (:t, :e, :e, :r, :h, :a)"
                            " RETURNING id"
                        ),
                        {
                            "t": tid,
                            "e": email,
                            "r": role,
                            "h": hash_password(password),
                            "a": active,
                        },
                    )
                ).scalar_one()
            )
    return tid, ids


async def _drop_tenant(app: FastAPI, tid: uuid.UUID) -> None:
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        for table in ("refresh_tokens", "users", "tenants"):
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (RLS scopes it)


@pytest.fixture
async def world(app: FastAPI) -> AsyncIterator[World]:
    suffix = uuid.uuid4().hex[:8]
    a_slug, b_slug = f"a-{suffix}", f"b-{suffix}"
    a_id, (priya_a, _, _) = await _add_tenant(
        app,
        a_slug,
        [
            (EMAIL, "analyst", PW_A, True),
            ("omar@example.ae", "controller", PW_OMAR, True),
            ("gone@example.ae", "viewer", PW_INACTIVE, False),
        ],
    )
    b_id, (priya_b,) = await _add_tenant(app, b_slug, [(EMAIL, "viewer", PW_B, True)])
    yield World(a_id, a_slug, b_id, b_slug, priya_a, priya_b)
    await _drop_tenant(app, a_id)
    await _drop_tenant(app, b_id)


async def _login(
    c: httpx2.AsyncClient, tenant: str, email: str = EMAIL, password: str = PW_A
) -> httpx2.Response:
    return await c.post(LOGIN, json={"tenant": tenant, "email": email, "password": password})


async def _refresh(c: httpx2.AsyncClient, token: str | None = None) -> httpx2.Response:
    """POST /refresh, with the client's cookie jar or an explicit (e.g. stolen) token."""
    headers = {"Cookie": f"{COOKIE}={token}"} if token else None
    return await c.post(REFRESH, headers=headers)


def _assert_refused(r: httpx2.Response) -> None:
    """Refused *after* the token was checked: only that path clears the cookie, so a
    missing cookie (a broken test) can't pass for a refused one."""
    assert r.status_code == 401, r.text
    assert r.json()["type"] == "https://cashflow.ae/errors/invalid-refresh"
    assert "max-age=0" in r.headers["set-cookie"].lower()


async def _sql(app: FastAPI, tid: uuid.UUID, sql: str, **params: object) -> object:
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        return (await s.execute(text(sql), params)).scalar_one()


# ================================================================== login
async def test_login_gives_a_token_and_a_locked_down_cookie(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        r = await _login(c, world.a_slug)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["token_type"], body["expires_in"]) == ("Bearer", 900)
        assert r.headers["cache-control"] == "no-store"
        cookie = r.headers["set-cookie"]
        for part in (
            "HttpOnly",
            "Secure",
            "SameSite=strict",
            "Path=/api/v1/auth",
            "Max-Age=604800",
        ):
            assert part.lower() in cookie.lower(), part
        assert "refresh_token" not in body  # the refresh token is never in the body

        me = await c.get(ME, headers={"Authorization": f"Bearer {body['access_token']}"})
        assert me.status_code == 200, me.text
        assert me.json()["user_id"] == str(world.priya_a)
        assert me.json()["tenant_slug"] == world.a_slug
        assert me.json()["role"] == "analyst"

    last_login = await _sql(
        app, world.a_id, "SELECT last_login_at FROM users WHERE id = :u", u=world.priya_a
    )
    assert last_login is not None


async def test_same_email_in_two_tenants_logs_into_the_right_one(
    app: FastAPI, world: World
) -> None:
    async with client(app) as c:
        rb = await _login(c, world.b_slug, password=PW_B)
        assert rb.status_code == 200, rb.text
        me = await c.get(ME, headers={"Authorization": f"Bearer {rb.json()['access_token']}"})
        assert me.json()["user_id"] == str(world.priya_b)
        assert me.json()["tenant_id"] == str(world.b_id)
        # Tenant A's password does not open Priya's account in tenant B.
        assert (await _login(c, world.b_slug, password=PW_A)).status_code == 401


async def test_email_and_company_code_are_case_insensitive(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        r = await _login(c, world.a_slug.upper(), email="  PRIYA@Example.AE ")
    assert r.status_code == 200, r.text


async def test_every_failure_looks_the_same(app: FastAPI, world: World) -> None:
    """Wrong password, unknown email, unknown tenant, deactivated user: one answer."""
    attempts = [
        (world.a_slug, EMAIL, WRONG),
        (world.a_slug, "nobody@example.ae", PW_A),
        ("no-such-tenant", EMAIL, PW_A),
        (world.a_slug, "gone@example.ae", PW_INACTIVE),  # right password, deactivated
    ]
    bodies = []
    async with client(app) as c:
        for tenant, email, password in attempts:
            r = await _login(c, tenant, email, password)
            assert r.status_code == 401, (tenant, email, r.text)
            body = r.json()
            body.pop("trace_id")
            bodies.append(body)
    assert all(b == bodies[0] for b in bodies)
    assert bodies[0]["type"] == "https://cashflow.ae/errors/invalid-credentials"


async def test_suspended_tenant_cannot_log_in(app: FastAPI, world: World) -> None:
    await _sql(app, world.a_id, "UPDATE tenants SET status = 'suspended' RETURNING 1")
    async with client(app) as c:
        assert (await _login(c, world.a_slug)).status_code == 401


async def test_weak_old_hash_is_upgraded_at_login(app: FastAPI, world: World) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PW_A)
    await _sql(
        app,
        world.a_id,
        "UPDATE users SET password_hash = :h WHERE id = :u RETURNING 1",
        h=weak,
        u=world.priya_a,
    )
    async with client(app) as c:
        assert (await _login(c, world.a_slug)).status_code == 200
    stored = await _sql(
        app, world.a_id, "SELECT password_hash FROM users WHERE id = :u", u=world.priya_a
    )
    assert isinstance(stored, str) and "m=65536,t=3,p=4" in stored


# ================================================================== refresh rotation
async def test_refresh_rotates_and_reuse_kills_the_family(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        first = (await _login(c, world.a_slug)).cookies[COOKIE]

        r = await c.post(REFRESH)
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        second = r.cookies[COOKIE]
        assert second != first
        me = await c.get(ME, headers={"Authorization": f"Bearer {r.json()['access_token']}"})
        assert me.status_code == 200

    # A thief replays the first (already used) token...
    async with client(app) as thief:
        _assert_refused(await _refresh(thief, first))

    # ...so the whole family is revoked: the real user's current token is dead too.
    async with client(app) as user:
        _assert_refused(await _refresh(user, second))

    revoked = await _sql(
        app,
        world.a_id,
        "SELECT count(*) FILTER (WHERE revoked_at IS NULL) FROM refresh_tokens WHERE user_id = :u",
        u=world.priya_a,
    )
    assert revoked == 0


async def test_refresh_picks_up_a_role_change(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        await _login(c, world.a_slug)
        await _sql(
            app,
            world.a_id,
            "UPDATE users SET role = 'viewer' WHERE id = :u RETURNING 1",
            u=world.priya_a,
        )
        r = await c.post(REFRESH)
    # The new access token itself carries the new role (/me would read it from the DB).
    claims = jwt.decode(r.json()["access_token"], options={"verify_signature": False})
    assert claims["role"] == "viewer"


async def test_deactivated_user_cannot_refresh(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        await _login(c, world.a_slug)
        await _sql(
            app,
            world.a_id,
            "UPDATE users SET is_active = false WHERE id = :u RETURNING 1",
            u=world.priya_a,
        )
        _assert_refused(await _refresh(c))


async def test_expired_refresh_token_is_refused(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        await _login(c, world.a_slug)
        await _sql(
            app,
            world.a_id,
            "UPDATE refresh_tokens SET created_at = now() - interval '8 days',"
            " expires_at = now() - interval '1 day' WHERE user_id = :u RETURNING 1",
            u=world.priya_a,
        )
        _assert_refused(await _refresh(c))


async def test_logout_revokes_and_is_idempotent(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        token = (await _login(c, world.a_slug)).cookies[COOKIE]
        r = await c.post(LOGOUT)
        assert r.status_code == 204
        assert "max-age=0" in r.headers["set-cookie"].lower()
        assert (await c.post(LOGOUT)).status_code == 204  # again: still fine

    async with client(app) as c:
        _assert_refused(await _refresh(c, token))


# ================================================================== login limits
async def test_l1_five_failures_lock_that_ip_and_email_only(app: FastAPI, world: World) -> None:
    async with client(app, ip="198.51.100.1") as c:
        for _ in range(5):
            assert (await _login(c, world.a_slug, password=WRONG)).status_code == 401
        r = await _login(c, world.a_slug)  # now even the right password is refused
        assert r.status_code == 429
        assert 0 < int(r.headers["retry-after"]) <= 900
        assert r.json()["type"] == "https://cashflow.ae/errors/too-many-attempts"
        # The same IP can still log in as someone else.
        r_omar = await _login(c, world.a_slug, "omar@example.ae", PW_OMAR)
        assert r_omar.status_code == 200
    async with client(app, ip="198.51.100.2") as office:  # Priya at her own desk
        assert (await _login(office, world.a_slug)).status_code == 200


async def test_success_clears_the_failure_count(app: FastAPI, world: World) -> None:
    async with client(app) as c:
        for _ in range(4):
            await _login(c, world.a_slug, password=WRONG)
        assert (await _login(c, world.a_slug)).status_code == 200
        for _ in range(4):
            assert (await _login(c, world.a_slug, password=WRONG)).status_code == 401
        assert (await _login(c, world.a_slug)).status_code == 200


async def test_l2_one_ip_trying_many_emails_is_slowed(app: FastAPI, world: World) -> None:
    async with client(app, ip="192.0.2.50") as c:
        codes = [
            (await _login(c, world.a_slug, f"user{i}@example.ae", WRONG)).status_code
            for i in range(31)
        ]
    assert codes[:30] == [401] * 30
    assert codes[30] == 429


async def test_l2_ipv6_neighbours_share_one_counter(app: FastAPI, world: World) -> None:
    for i in range(30):
        async with client(app, ip=f"2001:db8:9:9::{i + 1:x}") as c:
            await _login(c, world.a_slug, f"u{i}@example.ae", WRONG)
    async with client(app, ip="2001:db8:9:9:ffff::1") as c:  # same /64
        assert (await _login(c, world.a_slug)).status_code == 429


async def test_l3_account_lock_after_100_failures(app: FastAPI, world: World, redis: Redis) -> None:
    # 99 failures from a botnet are already counted (faster than 99 real requests).
    key = f"rl:login-acct:{account_key(world.a_slug, EMAIL)}"
    await redis.set(key, ACCOUNT_FAILURES - 1, ex=86400)
    async with client(app, ip="198.51.100.77") as c:
        assert (await _login(c, world.a_slug, password=WRONG)).status_code == 401
    locked_at = await _sql(
        app, world.a_id, "SELECT locked_at FROM users WHERE id = :u", u=world.priya_a
    )
    assert locked_at is not None
    # The lock is in Postgres: clearing Redis doesn't undo it.
    await redis.flushdb()
    async with client(app, ip="198.51.100.78") as c:
        r = await _login(c, world.a_slug)
        assert r.status_code == 403
        assert r.json()["type"] == "https://cashflow.ae/errors/account-locked"
        # ...while a wrong password still gets the plain 401 (a guesser learns nothing).
        assert (await _login(c, world.a_slug, password=WRONG)).status_code == 401


async def test_login_fails_closed_when_redis_is_down(world: World) -> None:
    app = create_app(_test_settings(redis_url=SecretStr("redis://localhost:6390/0")))
    async with app.router.lifespan_context(app), client(app) as c:
        r = await _login(c, world.a_slug)
    assert r.status_code == 503
    assert r.headers["retry-after"] == "30"


async def test_every_limiter_call_fails_closed_without_redis() -> None:
    limiter = LoginLimiter(Redis.from_url("redis://localhost:6390/0", socket_connect_timeout=1))
    for call in (limiter.check, limiter.record_failure, limiter.record_success):
        with pytest.raises(LimiterUnavailableError):
            await call("203.0.113.1", "0" * 64)


# ================================================================== the lookups themselves
async def test_lookups_return_only_their_columns(app: FastAPI, world: World) -> None:
    async with app.state.sessionmaker() as s, s.begin():
        user = (
            (
                await s.execute(
                    text("SELECT * FROM auth_find_local_user(:t, :e)"),
                    {"t": world.a_slug, "e": EMAIL},
                )
            )
            .mappings()
            .one()
        )
        assert set(user) == {
            "user_id",
            "tenant_id",
            "role",
            "password_hash",
            "is_active",
            "locked_at",
        }
        token = await s.execute(text("SELECT * FROM auth_find_refresh_token(:h)"), {"h": "0" * 64})
        assert list(token.keys()) == ["token_id", "user_id", "tenant_id", "family_id", "state"]
        # The app role still can't read users directly without a tenant.
        assert (await s.execute(text("SELECT count(*) FROM users"))).scalar_one() == 0
