"""Which outside system a consumer's error came from, and one circuit breaker per system
(phase 5.5, ADR-034 amendment; found by the chaos drill, `docs/runbooks/incident-001.md`).

**The problem it fixes.** A Kafka consumer retries a failing message in place for ~31 s, then
dead-letters it so the partition can move on (5.3). That is right for a bad *message*. It is
wrong for a down *dependency*: during a 2-minute ERP outage the erp-writer dead-lettered a
good payment every ~31 s, each one needing a task and a person's replay afterwards, and the
messages behind it waited anyway.

**The policy.** Errors that say "this system is down" (the ERP's 5xx / timeouts, Temporal
unavailable, our Postgres unreachable) count on that system's breaker. When it opens, the
consumer **pauses** (Kafka `pause()` on its partitions, still polling so it stays in its group)
and holds the message in hand; the messages behind it **wait in Kafka**, not in a DLQ. While
the breaker is open these failures **don't use up the message's attempts**. Every `open_s`
the held message is tried once (half-open): success → the breaker closes, consumption resumes;
failure → open again. Errors that say "this message is wrong" (poison, permanent, data errors)
never touch a breaker and still go to the DLQ at once; unknown errors keep the 5.3 path
(retries, then the DLQ).

Values (as `llm/breaker.py`'s class, its own settings): open after **3 consecutive** dependency
failures (the 3rd attempt of one message, ~1.5 to 3 s of backoff in: always before the 6th attempt
that would dead-letter it); probe every **15 s** (resilience4j's default wait in the open
state is 60 s, Polly's break duration 5 s; 15 s bounds the extra delay after a recovery and
costs 4 probes a minute against a system that is down). The failure-rate rule is off: one
consumer handles one message at a time, so "in a row" is the signal.

The price: a dependency that stays down stops its consumer (lag grows: alert on lag and on a
pause longer than 10 minutes), and a message that fails *transiently for itself alone* (one
invoice the ERP always answers 503 for) holds its consumer until a person moves it
(runbook events-kafka.md section 10).
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from sqlalchemy.exc import DBAPIError, DisconnectionError, OperationalError
from sqlalchemy.exc import InterfaceError as SAInterfaceError
from temporalio.service import RPCError, RPCStatusCode

from cashflow.connectors.base import TransientConnectorError
from cashflow.llm.breaker import BreakerSettings, CircuitBreaker


class Dependency(StrEnum):
    ERP = "erp"  # the tenant's ERP connector (the erp-writer)
    TEMPORAL = "temporal"  # the signaller and collections consumers signal workflows
    POSTGRES = "postgres"  # our own database: every consumer


SETTINGS = BreakerSettings(
    consecutive_failures=3,
    failure_rate=1.0,  # never by rate (min_calls out of reach): one message at a time
    window_s=60.0,
    min_calls=1_000_000,
    open_s=15.0,
)

_TEMPORAL_DOWN = frozenset(
    {
        RPCStatusCode.UNAVAILABLE,
        RPCStatusCode.DEADLINE_EXCEEDED,
        RPCStatusCode.RESOURCE_EXHAUSTED,
    }
)


def dependency_of(exc: BaseException) -> Dependency | None:
    """The system an error says is down, or None (the message's own problem, or unknown)."""
    if isinstance(exc, TransientConnectorError):
        return Dependency.ERP
    if isinstance(exc, RPCError):
        return Dependency.TEMPORAL if exc.status in _TEMPORAL_DOWN else None
    if isinstance(exc, DisconnectionError | SAInterfaceError | OperationalError):
        return Dependency.POSTGRES
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        return Dependency.POSTGRES
    return None


def breakers(
    clock: Callable[[], float] | None = None, settings: BreakerSettings = SETTINGS
) -> dict[Dependency, CircuitBreaker]:
    """One breaker per dependency, for one consumer (each consumer learns on its own)."""
    if clock is None:
        return {d: CircuitBreaker(f"consumer:{d}", settings) for d in Dependency}
    return {d: CircuitBreaker(f"consumer:{d}", settings, clock) for d in Dependency}
