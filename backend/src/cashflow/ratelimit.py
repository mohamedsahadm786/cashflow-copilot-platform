"""API rate limits as token buckets in Redis (docs/BLUEPRINT.md section 17).

A bucket holds up to `capacity` tokens and refills steadily (`capacity` per `period`). Each
request takes one token; an empty bucket means `429`. Unlike a per-minute counter, a bucket
can't let 2x through at a minute boundary (300 at 10:00:59 + 300 at 10:01:00), and it still
allows a short burst after a quiet spell. Stripe describes the same method.

One Lua script per request, run atomically inside Redis (one round trip): refill by the
time passed, take a token if there is one, save, return allowed / remaining / wait. The
clock is Redis's own (`TIME`), so clock drift between api pods doesn't matter.

| Rule | Key                        | Default       |
|------|----------------------------|---------------|
| A1   | t:{t}:rl:user:{user}       | 300 / minute  |
| A2   | t:{t}:rl:tenant            | 3,000 / min   |
| A3   | t:{t}:rl:upload            | 30 / hour     |
| A4   | t:{t}:rl:export:{user}     | 10 / minute   |
| A5   | rl:anon:{ip}               | 60 / minute   |
| L4   | t:{t}:rl:refresh:{user}    | 10 / minute   |
| A6   | t:{t}:rl:mcp:{user}:{client} | 60 / minute (4.4: each MCP request, per user + client) |
| A7   | t:{t}:rl:invite            | 20 / hour (6.6c: invitations sent, per tenant)  |
| A8   | rl:platform:tenant:{user}  | 10 / hour (6.6c: companies created, per platform user) |
| A9   | rl:dcr:{ip}                | 10 / hour (6.6c: MCP client registrations, per IP) |
| A10  | rl:reset-ip:{ip}           | 20 / hour (6.6d: password-reset requests, per IP)  |
| A11  | rl:reset-acct:{account}    | 3 / hour (6.6d: reset e-mails per account, a hash) |

If Redis is down, these limits **fail open**: the request is allowed and a warning is
logged. Being slowed down by our own outage would hurt every customer, and nothing here
guards against password guessing (the login limits do, and they fail closed).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

from cashflow.config import Settings

log = logging.getLogger(__name__)

# KEYS[1] = bucket. ARGV = capacity, refill per second, idle expiry (s).
# Returns {allowed (0/1), tokens left, seconds until a token, seconds until full} as strings:
# Redis would truncate Lua numbers to integers.
_BUCKET_SCRIPT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil or ts == nil then
  tokens = capacity
  ts = now
end
tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)
local allowed = 0
local wait = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  wait = (1 - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return {allowed, tostring(tokens), tostring(wait), tostring((capacity - tokens) / rate)}
"""


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    capacity: int
    period_seconds: int

    @property
    def refill_per_second(self) -> float:
        return self.capacity / self.period_seconds


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int  # seconds until the next token (0 when allowed)
    reset: int  # seconds until the bucket is full again

    def headers(self) -> dict[str, str]:
        """`RateLimit-*` headers, so a client can see how much is left (like GitHub)."""
        return {
            "RateLimit-Limit": str(self.limit),
            "RateLimit-Remaining": str(self.remaining),
            "RateLimit-Reset": str(self.reset),
        }


class RateLimitedError(Exception):
    def __init__(self, decision: Decision) -> None:
        super().__init__(f"rate limited, retry after {decision.retry_after}s")
        self.decision = decision


@dataclass(frozen=True, slots=True)
class Rules:
    user: Rule
    tenant: Rule
    upload: Rule
    export: Rule
    anonymous: Rule
    refresh: Rule
    mcp: Rule
    invite: Rule
    tenant_create: Rule
    dcr: Rule
    reset_ip: Rule
    reset_account: Rule

    @classmethod
    def from_settings(cls, settings: Settings) -> Rules:
        return cls(
            user=Rule("A1 user", settings.rate_limit_user_per_minute, 60),
            tenant=Rule("A2 tenant", settings.rate_limit_tenant_per_minute, 60),
            upload=Rule("A3 upload", settings.rate_limit_upload_per_hour, 3600),
            export=Rule("A4 export", settings.rate_limit_export_per_minute, 60),
            anonymous=Rule("A5 anonymous", settings.rate_limit_anonymous_per_minute, 60),
            refresh=Rule("L4 refresh", settings.rate_limit_refresh_per_minute, 60),
            mcp=Rule("A6 mcp", settings.rate_limit_mcp_per_minute, 60),
            invite=Rule("A7 invite", settings.rate_limit_invite_per_hour, 3600),
            tenant_create=Rule(
                "A8 tenant_create", settings.rate_limit_tenant_create_per_hour, 3600
            ),
            dcr=Rule("A9 dcr", settings.rate_limit_dcr_per_hour, 3600),
            reset_ip=Rule("A10 reset_ip", settings.rate_limit_reset_per_ip_per_hour, 3600),
            reset_account=Rule(
                "A11 reset_account", settings.rate_limit_reset_per_account_per_hour, 3600
            ),
        )


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._script = redis.register_script(_BUCKET_SCRIPT)

    async def hit(self, key: str, rule: Rule) -> Decision | None:
        """Take one token. None means Redis is unavailable (the caller lets the request in)."""
        try:
            allowed, tokens, wait, full = await self._script(
                keys=[key],
                # Idle expiry: twice the period, so a quiet bucket disappears on its own.
                args=[rule.capacity, rule.refill_per_second, 2 * rule.period_seconds],
            )
        except RedisError:
            log.warning("rate limiter unavailable, allowing the request", extra={"rule": rule.name})
            return None
        return Decision(
            allowed=bool(int(allowed)),
            limit=rule.capacity,
            remaining=math.floor(float(tokens)),
            retry_after=math.ceil(float(wait)) if not int(allowed) else 0,
            reset=math.ceil(float(full)),
        )

    async def enforce(self, key: str, rule: Rule) -> Decision | None:
        """Like `hit`, but raises `RateLimitedError` when the bucket is empty."""
        decision = await self.hit(key, rule)
        if decision is not None and not decision.allowed:
            raise RateLimitedError(decision)
        return decision
