"""The two places the gateway touches Postgres: the tenant's AI policy, and `llm_usage`.

Both go through `tenant_transaction`, so row-level security applies: the gateway can only
ever read its own tenant's row and write its own tenant's usage.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import LlmCallStatus, LlmMode, LlmTask, ResidencyTier, TenantStatus
from cashflow.db.models.access import Tenant
from cashflow.db.models.ai import LlmUsage
from cashflow.llm.types import PromptRef, TenantNotAllowed, TenantPolicy, Usage
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

POLICY_CACHE_TTL_S = 60  # a tier or budget change applies within a minute


def policy_cache_key(tenant_id: uuid.UUID) -> str:
    return f"t:{tenant_id}:cache:tier"


class TenantPolicySource:
    """Tier + daily budget, cached in Redis for 60 s (section 13.2 step 1).

    Suspended tenants get `TenantNotAllowed`: no AI work, no spend. If Redis is down the
    policy is read from Postgres every time (slower, still correct).
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Redis) -> None:
        self._sm = sessionmaker
        self._redis = redis

    async def get(self, tenant_id: uuid.UUID) -> TenantPolicy:
        key = policy_cache_key(tenant_id)
        try:
            cached = await self._redis.get(key)
        except RedisError:
            log.warning("llm policy cache unavailable; reading Postgres", exc_info=True)
            cached = None
        if cached is not None:
            data = json.loads(cached)
            return TenantPolicy(tenant_id, ResidencyTier(data["tier"]), Decimal(data["budget"]))

        async with tenant_transaction(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(Tenant.residency_tier, Tenant.daily_llm_budget_usd, Tenant.status)
                )
            ).one_or_none()
        if row is None:
            raise TenantNotAllowed(f"tenant {tenant_id} not found")
        if row.status is TenantStatus.SUSPENDED:
            raise TenantNotAllowed(f"tenant {tenant_id} is suspended")
        policy = TenantPolicy(tenant_id, row.residency_tier, row.daily_llm_budget_usd)
        try:
            await self._redis.set(
                key,
                json.dumps({"tier": policy.tier.value, "budget": str(policy.daily_budget_usd)}),
                ex=POLICY_CACHE_TTL_S,
            )
        except RedisError:
            log.warning("llm policy cache write failed", exc_info=True)
        return policy


@dataclass(frozen=True, slots=True)
class UsageRecord:
    tenant_id: uuid.UUID
    task: LlmTask
    prompt: PromptRef
    tier: ResidencyTier
    mode: LlmMode
    provider: str | None
    model: str | None
    usage: Usage
    cost_usd: Decimal
    latency_ms: int
    status: LlmCallStatus
    quarantined: bool
    workflow_id: str | None
    trace_id: str | None


class UsageStore:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def write(self, r: UsageRecord) -> None:
        async with tenant_transaction(self._sm, r.tenant_id) as s:
            s.add(
                LlmUsage(
                    tenant_id=r.tenant_id,
                    task=r.task,
                    prompt_name=r.prompt.name,
                    prompt_version=r.prompt.version,
                    tier=r.tier,
                    mode=r.mode,
                    provider=r.provider,
                    model=r.model,
                    input_tokens=r.usage.input_tokens,
                    output_tokens=r.usage.output_tokens,
                    cached_tokens=r.usage.cache_read_tokens,
                    cache_write_tokens=r.usage.cache_write_tokens,
                    cost_usd=r.cost_usd,
                    latency_ms=r.latency_ms,
                    status=r.status,
                    quarantined=r.quarantined,
                    workflow_id=r.workflow_id,
                    trace_id=r.trace_id,
                )
            )

    async def spent_on(self, tenant_id: uuid.UUID, day: dt.date) -> Decimal:
        """The tenant's spend for one UTC day: the truth the Redis counter copies."""
        start = dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC)
        async with tenant_transaction(self._sm, tenant_id) as s:
            total = (
                await s.execute(
                    select(func.coalesce(func.sum(LlmUsage.cost_usd), 0)).where(
                        LlmUsage.created_at >= start,
                        LlmUsage.created_at < start + dt.timedelta(days=1),
                    )
                )
            ).scalar_one()
        return Decimal(total)
