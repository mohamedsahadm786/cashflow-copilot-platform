"""The per-tenant daily LLM budget (docs/BLUEPRINT.md section 13.2 step 4).

Reserve before the call, settle after:

    reserve  $0.012 (the worst case: the whole prompt + the full answer cap)
    call     ...actual cost $0.0033
    settle   add $0.0033 - $0.012 to the counter, so it holds the real spend

Why reserve instead of "check, then add": ten calls checked at the same moment would all
see $4.99 of $5.00 and all go through. The reservation is one Lua script, atomic inside
Redis, so the tenth call already sees the first nine. The overshoot is at most the
difference between estimates and actual costs, never the whole budget again.

The counter is an integer in **micro-dollars** (`INCRBY`), not a float (`INCRBYFLOAT`),
so a thousand small additions don't drift. Key `t:{t}:llm:spend:{yyyy-mm-dd}`, UTC day,
expires after 48 h.

Truth is `llm_usage` in Postgres. When the key is missing (expired, Redis restarted) it is
seeded from Postgres before the first reservation. When Redis is down, the check reads
Postgres directly: the budget is a money guard, so it degrades to slower, not to off.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from decimal import ROUND_CEILING, Decimal
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from cashflow.llm.types import BudgetExceeded

log = logging.getLogger(__name__)

KEY_TTL_S = 48 * 3600
MICROS = Decimal(1_000_000)

# KEYS[1] = the day's counter (micro-USD). ARGV = amount, budget, ttl.
# Returns {1, new total} when reserved, {0, current total} when it would go over.
_RESERVE = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
local amount = tonumber(ARGV[1])
if current + amount > tonumber(ARGV[2]) then
  return {0, current}
end
local total = redis.call('INCRBY', KEYS[1], amount)
redis.call('EXPIRE', KEYS[1], ARGV[3])
return {1, total}
"""

# Settle only an existing counter: if the key vanished (evicted, flushed) a lone negative
# delta must not become the new total. The next reservation reseeds it from Postgres.
_SETTLE = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return redis.call('INCRBY', KEYS[1], ARGV[1])
end
return false
"""


def to_micros(usd: Decimal) -> int:
    return int((usd * MICROS).to_integral_value(rounding=ROUND_CEILING))


def from_micros(micros: int) -> Decimal:
    return Decimal(micros) / MICROS


def spend_key(tenant_id: uuid.UUID, day: dt.date) -> str:
    return f"t:{tenant_id}:llm:spend:{day.isoformat()}"


class SpentOn(Protocol):
    async def spent_on(self, tenant_id: uuid.UUID, day: dt.date) -> Decimal: ...


class SpendCounter(Protocol):
    async def reserve(
        self, tenant_id: uuid.UUID, day: dt.date, amount: Decimal, budget: Decimal
    ) -> None:
        """Hold `amount` against today's budget, or raise BudgetExceeded."""

    async def settle(
        self, tenant_id: uuid.UUID, day: dt.date, reserved: Decimal, actual: Decimal
    ) -> None:
        """Replace a reservation by what the call really cost (0 if it failed)."""


class RedisSpendCounter:
    def __init__(self, redis: Redis, truth: SpentOn) -> None:
        self._redis = redis
        self._truth = truth
        self._reserve = redis.register_script(_RESERVE)
        self._settle = redis.register_script(_SETTLE)

    async def reserve(
        self, tenant_id: uuid.UUID, day: dt.date, amount: Decimal, budget: Decimal
    ) -> None:
        key = spend_key(tenant_id, day)
        try:
            if not await self._redis.exists(key):
                seed = to_micros(await self._truth.spent_on(tenant_id, day))
                await self._redis.set(key, seed, ex=KEY_TTL_S, nx=True)
            ok, total = await self._reserve(
                keys=[key], args=[to_micros(amount), to_micros(budget), KEY_TTL_S]
            )
        except RedisError:
            log.warning("llm spend counter unavailable; checking Postgres", exc_info=True)
            spent = await self._truth.spent_on(tenant_id, day)
            if spent + amount > budget:
                raise BudgetExceeded(tenant_id, spent, budget) from None
            return
        if not ok:
            raise BudgetExceeded(tenant_id, from_micros(int(total)), budget)

    async def settle(
        self, tenant_id: uuid.UUID, day: dt.date, reserved: Decimal, actual: Decimal
    ) -> None:
        delta = to_micros(actual) - to_micros(reserved)
        if delta == 0:
            return
        try:
            await self._settle(keys=[spend_key(tenant_id, day)], args=[delta])
        except RedisError:
            # The row in llm_usage is still written; the counter is reseeded from it later.
            log.warning("llm spend counter settle failed", exc_info=True)
