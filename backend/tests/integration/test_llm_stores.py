"""The gateway's real stores against Postgres + Redis (make up-lite, then make test-int).

- the Redis spend counter: atomic reservations, settle, seeding from Postgres, and the
  Postgres fallback when Redis is down
- the tenant policy: read under RLS, cached, suspended tenants refused
- `llm_usage`: written under RLS, invisible to another tenant, CHECKs enforced
- the whole gateway in replay mode on the real stores (the CI path)
"""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from cashflow.db.enums import LlmCallStatus, LlmMode, LlmTask, ResidencyTier
from cashflow.llm.budget import RedisSpendCounter, spend_key
from cashflow.llm.catalog import ModelClass
from cashflow.llm.fixtures import FixtureStore, Recording, fixture_key
from cashflow.llm.gateway import build_gateway
from cashflow.llm.prompts import PromptStore
from cashflow.llm.types import (
    AiSchema,
    BudgetExceeded,
    CallContext,
    PromptRef,
    TenantNotAllowed,
    Usage,
)
from cashflow.llm.usage import TenantPolicySource, UsageRecord, UsageStore, policy_cache_key
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    REDIS_TEST_URL,
    drop_tenant,
    migrate_test_db,
    running_app,
    settings_for_tests,
    sql,
)

pytestmark = pytest.mark.integration
TODAY = dt.datetime.now(dt.UTC).date()


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    async with running_app() as a:
        yield a


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


async def _tenant(app: FastAPI, *, tier: str = "global", status: str = "active") -> uuid.UUID:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text(
                "INSERT INTO tenants (id, slug, name, residency_tier, status,"
                " daily_llm_budget_usd) VALUES (:i, :s, :s, :tier, :st, 5)"
            ),
            {"i": tid, "s": f"llm-{tid.hex[:8]}", "tier": tier, "st": status},
        )
    return tid


@pytest.fixture
async def tenants(app: FastAPI) -> AsyncIterator[tuple[uuid.UUID, uuid.UUID]]:
    a, b = await _tenant(app), await _tenant(app)
    yield a, b
    for t in (a, b):
        await drop_tenant(app, t, ("llm_usage",))


def _record(tenant_id: uuid.UUID, cost: str, **overrides: object) -> UsageRecord:
    values: dict[str, object] = {
        "tenant_id": tenant_id,
        "task": LlmTask.REASON,
        "prompt": PromptRef("match_test", 1),
        "tier": ResidencyTier.GLOBAL,
        "mode": LlmMode.LIVE,
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "usage": Usage(350, 120, 1500, 0),
        "cost_usd": Decimal(cost),
        "latency_ms": 2140,
        "status": LlmCallStatus.OK,
        "quarantined": False,
        "workflow_id": "wf-1",
        "trace_id": "4bf9",
    } | overrides
    return UsageRecord(**values)  # type: ignore[arg-type]


# ---------------------------------------------------------------- llm_usage
async def test_usage_rows_are_written_and_only_their_tenant_sees_them(
    app: FastAPI, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, b = tenants
    store = UsageStore(app.state.sessionmaker)
    await store.write(_record(a, "0.002200"))
    await store.write(_record(a, "0.001000"))

    assert await store.spent_on(a, TODAY) == Decimal("0.003200")
    assert await store.spent_on(b, TODAY) == 0
    assert await sql(app, b, "SELECT count(*) FROM llm_usage") == 0
    assert await store.spent_on(a, TODAY - dt.timedelta(days=1)) == 0


async def test_a_replayed_row_cannot_carry_a_cost(
    app: FastAPI, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    with pytest.raises(IntegrityError, match="ck_llm_usage_replay_is_free"):
        await UsageStore(app.state.sessionmaker).write(
            _record(tenants[0], "0.01", mode=LlmMode.REPLAY)
        )


# ---------------------------------------------------------------- tenant policy
async def test_policy_is_read_under_rls_then_cached(
    app: FastAPI, redis: Redis, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = tenants
    policy = await TenantPolicySource(app.state.sessionmaker, redis).get(a)
    assert (policy.tier, policy.daily_budget_usd) == (ResidencyTier.GLOBAL, Decimal("5.00"))
    assert 0 < await redis.ttl(policy_cache_key(a)) <= 60


async def test_a_suspended_tenant_gets_no_ai(app: FastAPI, redis: Redis) -> None:
    t = await _tenant(app, status="suspended")
    try:
        with pytest.raises(TenantNotAllowed, match="suspended"):
            await TenantPolicySource(app.state.sessionmaker, redis).get(t)
    finally:
        await drop_tenant(app, t, ("llm_usage",))


# ---------------------------------------------------------------- spend counter
async def test_concurrent_reservations_never_pass_the_budget(
    app: FastAPI, redis: Redis, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = tenants
    counter = RedisSpendCounter(redis, UsageStore(app.state.sessionmaker))
    results = await asyncio.gather(
        *(counter.reserve(a, TODAY, Decimal("1.00"), Decimal("5.00")) for _ in range(20)),
        return_exceptions=True,
    )
    assert sum(r is None for r in results) == 5  # exactly $5.00 worth, never more
    assert all(isinstance(r, BudgetExceeded) for r in results if r is not None)
    assert int(await redis.get(spend_key(a, TODAY)) or 0) == 5_000_000


async def test_settle_replaces_the_reservation_by_the_real_cost(
    app: FastAPI, redis: Redis, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = tenants
    counter = RedisSpendCounter(redis, UsageStore(app.state.sessionmaker))
    await counter.reserve(a, TODAY, Decimal("0.024480"), Decimal("5"))
    await counter.settle(a, TODAY, Decimal("0.024480"), Decimal("0.002200"))
    assert int(await redis.get(spend_key(a, TODAY)) or 0) == 2_200
    assert 0 < await redis.ttl(spend_key(a, TODAY)) <= 48 * 3600


async def test_a_missing_counter_is_seeded_from_postgres(
    app: FastAPI, redis: Redis, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = tenants
    store = UsageStore(app.state.sessionmaker)
    await store.write(_record(a, "4.999000"))  # spent before Redis lost its data
    counter = RedisSpendCounter(redis, store)
    with pytest.raises(BudgetExceeded):
        await counter.reserve(a, TODAY, Decimal("0.01"), Decimal("5"))


async def test_settle_on_a_vanished_counter_does_not_create_a_negative_one(
    app: FastAPI, redis: Redis, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = tenants
    counter = RedisSpendCounter(redis, UsageStore(app.state.sessionmaker))
    await counter.settle(a, TODAY, Decimal("0.02"), Decimal("0.001"))
    assert await redis.exists(spend_key(a, TODAY)) == 0


async def test_with_redis_down_the_budget_is_checked_in_postgres(
    app: FastAPI, tenants: tuple[uuid.UUID, uuid.UUID]
) -> None:
    a, _ = tenants
    store = UsageStore(app.state.sessionmaker)
    await store.write(_record(a, "4.999000"))
    dead = Redis.from_url("redis://localhost:1/0", socket_connect_timeout=0.2)
    try:
        counter = RedisSpendCounter(dead, store)
        with pytest.raises(BudgetExceeded):
            await counter.reserve(a, TODAY, Decimal("0.01"), Decimal("5"))
        await counter.reserve(a, TODAY, Decimal("0.0005"), Decimal("5"))  # still fits
    finally:
        await dead.aclose()


# ---------------------------------------------------------------- the whole gateway
class Verdict(AiSchema):
    schema_version: ClassVar[int] = 1
    invoice_ids: list[str]
    confidence: float


async def test_replay_on_the_real_stores_writes_one_free_row(
    app: FastAPI, redis: Redis, tenants: tuple[uuid.UUID, uuid.UUID], tmp_path: Path
) -> None:
    a, _ = tenants
    prompts = tmp_path / "prompts" / "match_test"
    prompts.mkdir(parents=True)
    (prompts / "v1.md").write_text(
        "<!-- system -->\nMatch.\n<!-- user -->\nLine: $line\n", encoding="utf-8"
    )
    settings = settings_for_tests(llm_mode=LlmMode.REPLAY, llm_fixtures_dir=tmp_path / "fx")
    gateway = build_gateway(
        settings,
        app.state.sessionmaker,
        redis,
        providers={},
        prompts=PromptStore(tmp_path / "prompts"),
    )
    key = fixture_key(
        prompt=PromptRef("match_test", 1),
        variables={"line": "TECHMART PMT"},
        schema_name="Verdict",
        schema_version=1,
        model_class=ModelClass.MID,
    )
    FixtureStore(tmp_path / "fx").save(
        key,
        Recording('{"invoice_ids": ["INV-1043"], "confidence": 0.9}', "anthropic", "m", Usage()),
        dt.datetime.now(dt.UTC),
    )

    result = await gateway.complete(
        task=LlmTask.REASON,
        tenant_id=a,
        prompt=PromptRef("match_test", 1),
        variables={"line": "TECHMART PMT"},
        schema=Verdict,
        ctx=CallContext(workflow_id="wf-1"),
    )
    assert result.value.invoice_ids == ["INV-1043"]
    row = await sql(app, a, "SELECT status || ':' || mode || ':' || cost_usd FROM llm_usage")
    assert row == "ok:replay:0.000000"
