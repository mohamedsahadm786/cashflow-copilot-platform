"""Login rate limits L1-L3 in Redis (docs/BLUEPRINT.md sections 12.3 and 17).

| Limit | Counted per          | Rule                                | Stops                     |
|-------|----------------------|-------------------------------------|---------------------------|
| L1    | (IP, tenant + email) | 5 failures -> pair locked 15 min    | guessing one password     |
| L2    | IP                   | 30 tries/min; 100 failures -> 1 h   | one machine, many emails  |
| L3    | tenant + email       | 100 failures in 24 h -> user locked | a botnet over many IPs    |

L3 only *counts* here; the service locks the user row, so the lock survives a Redis restart.

Login has no tenant yet, so the keys have no `t:` prefix. The email is hashed into the key:
no personal data sits in Redis. Each counter is one atomic Lua call: count, start the
window on the first hit, and restart it at the threshold (so a lock lasts its full time).

If Redis is down, login **fails closed**: no unlimited password guessing during an outage.
"""

from __future__ import annotations

import hashlib
import ipaddress
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

TRIES_PER_IP = 30  # L2, per minute, any result
TRIES_WINDOW = 60
IP_FAILURES = 100  # L2
IP_BLOCK = 3600
PAIR_FAILURES = 5  # L1
PAIR_LOCK = 900
ACCOUNT_FAILURES = 100  # L3 (the NIST SP 800-63B ceiling)
ACCOUNT_WINDOW = 86400

# KEYS[1] = counter. ARGV = window seconds, threshold, seconds to (re)start at the threshold.
_COUNT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
if n == tonumber(ARGV[2]) then redis.call('EXPIRE', KEYS[1], ARGV[3]) end
return n
"""


class LoginLimitedError(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"retry after {retry_after}s")
        self.retry_after = max(retry_after, 1)


class LimiterUnavailableError(Exception):
    """Redis can't be reached; the caller refuses the login."""


def client_key(ip: str | None) -> str:
    """The IP as counted. An IPv6 user usually controls a whole /64, so all of it counts as
    one address; otherwise an attacker would rotate through 2^64 addresses for free."""
    if not ip:
        return "unknown"
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip  # e.g. the test client's "testclient"
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:  # ::ffff:1.2.3.4 is just 1.2.3.4
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((addr, 64), strict=False).network_address) + "/64"
    return str(addr)


def account_key(tenant_slug: str, email: str) -> str:
    return hashlib.sha256(f"{tenant_slug.lower()}:{email.lower()}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class FailureCounts:
    pair: int
    ip: int
    account: int


class LoginLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._count = redis.register_script(_COUNT)

    @staticmethod
    def _keys(ip: str, account: str) -> tuple[str, str, str, str]:
        return (
            f"rl:login-ip:{ip}",  # L2 tries
            f"rl:login-ip-fail:{ip}",  # L2 failures
            f"rl:login:{ip}:{account}",  # L1
            f"rl:login-acct:{account}",  # L3
        )

    async def check(self, ip: str, account: str) -> None:
        """Before the password is checked: count this try, refuse if a limit is reached."""
        tries_key, ip_fail_key, pair_key, _ = self._keys(ip, account)
        try:
            tries = int(
                # Threshold 0 never matches: a plain one-minute window, never extended.
                await self._count(keys=[tries_key], args=[TRIES_WINDOW, 0, TRIES_WINDOW])
            )
            async with self._redis.pipeline(transaction=False) as pipe:
                pipe.get(ip_fail_key)
                pipe.ttl(ip_fail_key)
                pipe.get(pair_key)
                pipe.ttl(pair_key)
                pipe.ttl(tries_key)
                ip_fails, ip_ttl, pair_fails, pair_ttl, tries_ttl = await pipe.execute()
        except RedisError as exc:
            raise LimiterUnavailableError from exc
        if tries > TRIES_PER_IP:
            raise LoginLimitedError(int(tries_ttl))
        if int(ip_fails or 0) >= IP_FAILURES:
            raise LoginLimitedError(int(ip_ttl))
        if int(pair_fails or 0) >= PAIR_FAILURES:
            raise LoginLimitedError(int(pair_ttl))

    async def record_failure(self, ip: str, account: str) -> FailureCounts:
        _, ip_fail_key, pair_key, account_fail_key = self._keys(ip, account)
        try:
            pair = await self._count(keys=[pair_key], args=[PAIR_LOCK, PAIR_FAILURES, PAIR_LOCK])
            ip_fails = await self._count(keys=[ip_fail_key], args=[IP_BLOCK, IP_FAILURES, IP_BLOCK])
            account_fails = await self._count(
                keys=[account_fail_key], args=[ACCOUNT_WINDOW, ACCOUNT_FAILURES, ACCOUNT_WINDOW]
            )
        except RedisError as exc:
            raise LimiterUnavailableError from exc
        return FailureCounts(pair=int(pair), ip=int(ip_fails), account=int(account_fails))

    async def clear_account(self, account: str) -> None:
        """6.6d: a password reset clears L3's failure count (with the user row's lock), or
        the next wrong password would lock the account again at once."""
        try:
            await self._redis.delete(self._keys("", account)[3])
        except RedisError as exc:
            raise LimiterUnavailableError from exc

    async def record_success(self, ip: str, account: str) -> None:
        """A correct password clears L1 for this pair and L3's consecutive count."""
        _, _, pair_key, account_fail_key = self._keys(ip, account)
        try:
            await self._redis.delete(pair_key, account_fail_key)
        except RedisError as exc:
            raise LimiterUnavailableError from exc
