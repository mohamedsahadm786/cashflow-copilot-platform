"""API rate limits A1-A5 and L4 against real Redis (docs/BLUEPRINT.md section 17).

The bucket itself is tested with the real default numbers (the 301st request in a minute
is refused). The HTTP tests use small limits from settings, so they stay fast.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator

import pytest
from fastapi import APIRouter, Depends, FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text

from cashflow.api.deps import rate_limit
from cashflow.auth.passwords import hash_password
from cashflow.config import Settings
from cashflow.db.enums import Role
from cashflow.main import create_app
from cashflow.ratelimit import RateLimiter, Rule, Rules
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
    settings_for_tests,
)

pytestmark = pytest.mark.integration
PW = "a-long-test-password-1"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


async def _tenant(app: FastAPI) -> tuple[uuid.UUID, str, list[uuid.UUID]]:
    tid, slug = uuid.uuid4(), f"rl-{uuid.uuid4().hex[:8]}"
    ids = []
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"), {"i": tid, "s": slug}
        )
        for n in range(3):
            ids.append(
                (
                    await s.execute(
                        text(
                            "INSERT INTO users (tenant_id, email, display_name, role,"
                            " password_hash) VALUES (:t, :e, 'u', 'analyst', :h) RETURNING id"
                        ),
                        {"t": tid, "e": f"u{n}@example.ae", "h": hash_password(PW)},
                    )
                ).scalar_one()
            )
    return tid, slug, ids


# ================================================================== the bucket itself
async def test_a_burst_gets_300_plus_what_refilled_meanwhile(
    redis: Redis, settings: Settings
) -> None:
    """The real default (300/min = burst 300, refill 5/s): fired as fast as possible,
    request 301 is refused unless a token refilled while the first 300 ran."""
    rule = Rules.from_settings(settings).user
    limiter = RateLimiter(redis)
    started = time.monotonic()
    decisions = [await limiter.hit("t:x:rl:user:y", rule) for _ in range(400)]
    elapsed = time.monotonic() - started
    allowed = [d.allowed for d in decisions if d is not None]
    assert len(allowed) == 400
    refilled = elapsed * rule.refill_per_second
    assert allowed[:300] == [True] * 300
    assert 300 <= sum(allowed) <= 300 + refilled + 1
    assert allowed[-1] is False
    refused = next(d for d in decisions if d is not None and not d.allowed)
    assert refused.remaining == 0 and refused.retry_after == 1  # a token every 0.2 s


async def test_bucket_counts_down_and_refills(redis: Redis) -> None:
    rule = Rule("test", capacity=4, period_seconds=1)  # refills 4 per second
    limiter = RateLimiter(redis)
    seen = [await limiter.hit("k", rule) for _ in range(5)]
    assert [d.remaining for d in seen if d is not None][:4] == [3, 2, 1, 0]
    assert seen[4] is not None and not seen[4].allowed
    await asyncio.sleep(0.6)  # about 2 tokens back
    again = await limiter.hit("k", rule)
    assert again is not None and again.allowed


async def test_a_quiet_spell_never_saves_up_more_than_capacity(redis: Redis) -> None:
    """Idle time refills the bucket only up to its capacity: a user quiet for an hour can't
    then fire an hour's worth of requests at once."""
    rule = Rule("test", capacity=3, period_seconds=1)  # 3 per second
    limiter = RateLimiter(redis)
    await limiter.hit("quiet", rule)
    await asyncio.sleep(1.5)  # uncapped, this would bank 2 + 4.5 tokens
    allowed = 0
    for _ in range(10):
        decision = await limiter.hit("quiet", rule)
        allowed += decision is not None and decision.allowed
    assert 3 <= allowed <= 4  # the capacity, plus at most one refilled meanwhile


async def test_no_burst_at_the_window_edge(redis: Redis) -> None:
    """A per-minute counter would allow 2 x capacity across a boundary; a bucket can't."""
    rule = Rule("test", capacity=10, period_seconds=60)
    limiter = RateLimiter(redis)
    allowed = 0
    for _ in range(25):
        decision = await limiter.hit("edge", rule)
        allowed += decision is not None and decision.allowed
    assert allowed == 10


async def test_buckets_expire_when_idle(redis: Redis) -> None:
    await RateLimiter(redis).hit("idle", Rule("t", 5, 60))
    assert 0 < await redis.ttl("idle") <= 120  # twice the period


# ================================================================== over HTTP
async def test_a1_per_user_limit_and_headers(redis: Redis) -> None:
    async with running_app(rate_limit_user_per_minute=3) as app:
        tid, _, (u1, u2, _) = await _tenant(app)
        try:
            async with client(app) as c:
                h1 = bearer(app, u1, tid, Role.ANALYST)
                first = [await c.get("/api/v1/me", headers=h1) for _ in range(3)]
                assert [r.status_code for r in first] == [200, 200, 200]
                assert [r.headers["ratelimit-remaining"] for r in first] == ["2", "1", "0"]
                assert first[0].headers["ratelimit-limit"] == "3"
                refused = await c.get("/api/v1/me", headers=h1)
                assert refused.status_code == 429
                assert refused.json()["type"] == "https://cashflow.ae/errors/rate-limited"
                assert int(refused.headers["retry-after"]) >= 1
                assert refused.headers["ratelimit-remaining"] == "0"
                # Someone else in the same company is not affected.
                other = await c.get("/api/v1/me", headers=bearer(app, u2, tid, Role.ANALYST))
                assert other.status_code == 200
        finally:
            await drop_tenant(app, tid, ("users",))


async def test_a2_one_tenant_cannot_use_more_than_its_share(redis: Redis) -> None:
    async with running_app(rate_limit_user_per_minute=10, rate_limit_tenant_per_minute=4) as app:
        tid, _, users = await _tenant(app)
        other_tid, _, (stranger, _, _) = await _tenant(app)
        try:
            async with client(app) as c:
                codes = [
                    (
                        await c.get("/api/v1/me", headers=bearer(app, u, tid, Role.ANALYST))
                    ).status_code
                    for u in (users[0], users[0], users[1], users[2], users[1])
                ]
                assert codes == [200, 200, 200, 200, 429]
                # Another tenant has its own bucket.
                r = await c.get(
                    "/api/v1/me", headers=bearer(app, stranger, other_tid, Role.ANALYST)
                )
                assert r.status_code == 200
        finally:
            await drop_tenant(app, tid, ("users",))
            await drop_tenant(app, other_tid, ("users",))


async def test_a5_anonymous_routes_are_limited_per_ip(redis: Redis) -> None:
    async with running_app(rate_limit_anonymous_per_minute=2) as app:
        async with client(app, ip="198.51.100.9") as c:
            codes = [(await c.get("/.well-known/jwks.json")).status_code for _ in range(3)]
        async with client(app, ip="198.51.100.10") as c2:
            other = (await c2.get("/.well-known/jwks.json")).status_code
    assert codes == [200, 200, 429]
    assert other == 200


async def test_l4_refresh_is_limited_per_user(redis: Redis) -> None:
    async with running_app(rate_limit_refresh_per_minute=2) as app:
        tid, slug, _ = await _tenant(app)
        try:
            async with client(app) as c:
                login = await c.post(
                    "/api/v1/auth/login",
                    json={"tenant": slug, "email": "u0@example.ae", "password": PW},
                )
                assert login.status_code == 200, login.text
                codes = [(await c.post("/api/v1/auth/refresh")).status_code for _ in range(3)]
                assert codes == [200, 200, 429]
                # Refused before rotation: the current token still works once the bucket refills.
                await redis.flushdb()
                assert (await c.post("/api/v1/auth/refresh")).status_code == 200
        finally:
            await drop_tenant(app, tid, ("refresh_tokens", "users"))


async def test_api_limits_fail_open_without_redis() -> None:
    """Our Redis outage must not lock every customer out of the API."""
    async with running_app(redis_url=SecretStr("redis://localhost:6390/0")) as app:
        tid, _, (u1, _, _) = await _tenant(app)
        try:
            async with client(app) as c:
                r = await c.get("/api/v1/me", headers=bearer(app, u1, tid, Role.ANALYST))
            assert r.status_code == 200, r.text
            assert "ratelimit-limit" not in r.headers
        finally:
            await drop_tenant(app, tid, ("users",))


async def test_a3_a4_extra_limits_for_expensive_routes(redis: Redis) -> None:
    """Uploads (A3, per tenant) and exports (A4, per user) get their own, smaller buckets."""
    app = create_app(
        settings_for_tests(rate_limit_upload_per_hour=2, rate_limit_export_per_minute=1)
    )
    probe = APIRouter()

    @probe.post("/probe/upload", dependencies=[Depends(rate_limit(lambda r: r.upload, "tenant"))])
    async def upload() -> dict[str, bool]:
        return {"ok": True}

    @probe.get("/probe/export", dependencies=[Depends(rate_limit(lambda r: r.export, "user"))])
    async def export() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(probe)
    tid, u1, u2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()  # the probes never touch the DB
    async with app.router.lifespan_context(app), client(app) as c:
        h1, h2 = bearer(app, u1, tid, Role.ANALYST), bearer(app, u2, tid, Role.ANALYST)
        uploads = [(await c.post("/probe/upload", headers=h)).status_code for h in (h1, h2, h1)]
        exports = [(await c.get("/probe/export", headers=h)).status_code for h in (h1, h1, h2)]
    assert uploads == [200, 200, 429]  # shared by the whole tenant
    assert exports == [200, 429, 200]  # each user has their own


def test_rate_limit_scope_must_be_known() -> None:
    with pytest.raises(ValueError, match="per must be"):
        rate_limit(lambda r: r.upload, "planet")
