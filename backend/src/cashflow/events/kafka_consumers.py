"""Kafka-mode consumers (`EVENTS_BACKEND=kafka`, phase 5.3, ADR-034): the same handlers as the
Postgres bus, behind a Kafka transport, with effectively-once effects, retries and a DLQ.

**One message's life** (one consumer group per consumer, `cashflow.<consumer>`):

    poll → parse + validate (tenant header, JSON envelope, known type, schema version)
         │ poison (unreadable, no tenant, unknown type/version)  → DLQ now, commit, next
         │ a known type this consumer doesn't want              → commit, next
         │ 5.4: an older version upcast to the current one, the payload checked against its
         │   schema (unknown fields are fine); unreadable (no upcaster, invalid) → DLQ now
         ▼
    one tenant transaction (SET LOCAL app.tenant_id = the tenant_id header):
         insert inbox(consumer, event_id)  — already there → skip the work (a redelivery)
         the handler (ErpWriter / Signaller / CollectionsRelay: the 2.3b to 4.4 code, unchanged)
    COMMIT (Postgres)  →  then commit the Kafka offset (manual, synchronous)
         │ transient error (DB connection, ERP 5xx/timeout, Temporal down): retry in place
         │   after 1, 2, 4, 8, 16 s (equal jitter: each wait is 50 to 100 % of its step)
         │ permanent error, or still failing after the 5 retries → DLQ, commit, next

**Why the order matters:** Postgres first, offset second. A crash between the two → Kafka
redelivers → the inbox row is there → skipped. A crash before the Postgres commit → nothing
was written → redelivered → done once. So the effect happens once although Kafka delivers at
least once ("effectively once").

**DLQ** = topic `cashflow.dlq.<consumer>` (1 partition: an offset names one message): the
original key and value unchanged, the original headers, plus `dlq.*` headers (where it came
from, the error class and message cut to 500 characters, attempts, first and last failure).
Then one `manual_action` task in the message's tenant (one per original message, whichever
consumers dead-lettered it), so a person sees it. `make dlq-list` / `make dlq-replay`.

**Ordering:** per partition (key = `{tenant}:{aggregate}`). In-place retries keep it: the
partition waits for its slow message (≤ ~31 s, then the DLQ unblocks it). A message sent to
the DLQ is out of order once replayed: replay is a person's decision.

**A dependency down (5.5, `dependencies.py`, ADR-034 amendment):** an error that says the ERP,
Temporal or Postgres is down counts on that system's circuit breaker (opens after 3 in a row).
Open → the consumer **pauses** its partitions (still polling, so it keeps its group), holds the
message in hand, and tries it again every 15 s; the messages behind it wait in Kafka. Those
failures don't use up the message's attempts, so a dependency outage never fills the DLQ. The
first success closes the breaker and resumes consumption. The chaos drill found the old
behaviour (a good payment dead-lettered every ~31 s while the ERP was down).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import random
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, OperationalError
from sqlalchemy.exc import InterfaceError as SAInterfaceError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.service import RPCError, RPCStatusCode

from cashflow.config import AppEnv
from cashflow.connectors.base import (
    ErpConnector,
    PermanentConnectorError,
    TransientConnectorError,
)
from cashflow.db.enums import ArTaskKind, ArTaskStatus, Role
from cashflow.db.models.customers import ArTask
from cashflow.events import contracts
from cashflow.events.bus import BeforeCommit, Event, Handler, process
from cashflow.events.bus import readable as bus_readable
from cashflow.events.catalog import EVENT_AGGREGATES, SCHEMA_VERSIONS
from cashflow.events.dependencies import Dependency, breakers, dependency_of
from cashflow.events.erp_writer import OpenErp
from cashflow.llm.breaker import BreakerState, CircuitBreaker
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

BACKOFF_S = (1.0, 2.0, 4.0, 8.0, 16.0)  # the waits before retries 1..5 (approved 2 Dec 2026)
MAX_ATTEMPTS = 1 + len(BACKOFF_S)  # the first try + 5 retries
ERROR_CHARS = 500  # an error message in a DLQ header or a task: cut (it may quote anything)
DLQ_PREFIX = "cashflow.dlq."
DLQ_HEADER = "dlq."  # every header the DLQ adds starts with this (stripped on replay)
CRASH_EXIT = 70  # the exit code of a dev-only injected crash (EX_SOFTWARE)


def group_id(consumer: str) -> str:
    return f"cashflow.{consumer}"


def dlq_topic(consumer: str) -> str:
    return f"{DLQ_PREFIX}{consumer}"


# ------------------------------------------------------------------ one message, as read
@dataclass(frozen=True, slots=True)
class Raw:
    """A Kafka message as the transport hands it over (no client library type leaks in)."""

    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes | None
    headers: tuple[tuple[str, bytes], ...] = ()


def header_map(headers: Iterable[tuple[str, bytes | None]]) -> dict[str, str]:
    """Headers as text; a repeated name keeps its last value (Kafka allows repeats)."""
    return {k: (v or b"").decode("utf-8", errors="replace") for k, v in headers}


class Poison(Exception):
    """The message can never be processed as it is: retrying can't help."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind


def tenant_of(raw: Raw) -> uuid.UUID | None:
    """The `tenant_id` header as a UUID, or None (missing or not a UUID)."""
    value = header_map(raw.headers).get("tenant_id", "")
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def parse(raw: Raw) -> Event:
    """The 5.2 message → our `Event`, or `Poison`. The tenant comes from the header, and the
    envelope must agree with it: a message can never act on another tenant's rows."""
    headers = header_map(raw.headers)
    tenant = tenant_of(raw)
    if tenant is None:
        raise Poison("missing_tenant", "no valid tenant_id header")
    if not raw.value:
        raise Poison("bad_json", "empty value")
    try:
        envelope = json.loads(raw.value)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Poison("bad_json", str(exc)) from None
    if not isinstance(envelope, dict):
        raise Poison("bad_json", "the value is not a JSON object")
    event_type = envelope.get("event_type")
    if not isinstance(event_type, str) or not event_type:
        raise Poison("bad_envelope", "no event_type")
    if event_type not in EVENT_AGGREGATES:
        raise Poison("unknown_event_type", event_type)
    version = envelope.get("schema_version")
    if version is None:
        raise Poison("missing_schema_version", event_type)
    if type(version) is not int or version not in SCHEMA_VERSIONS[event_type]:
        raise Poison("unknown_schema_version", f"{event_type} v{version!r}")
    try:
        event_id = uuid.UUID(str(envelope.get("event_id")))
        envelope_tenant = uuid.UUID(str(envelope.get("tenant_id")))
    except ValueError:
        raise Poison("bad_envelope", "event_id or tenant_id is not a UUID") from None
    if envelope_tenant != tenant:
        raise Poison("tenant_mismatch", "the envelope's tenant_id differs from the header")
    if "id" in headers and headers["id"] != str(event_id):
        raise Poison("bad_envelope", "the id header differs from the envelope's event_id")
    if headers.get("event_type", event_type) != event_type:
        raise Poison("bad_envelope", "the event_type header differs from the envelope")
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise Poison("bad_envelope", "payload is not a JSON object")
    return Event(event_id, tenant, event_type, payload, attempt=1, schema_version=version)


def readable(event: Event) -> Event:
    """5.4: the payload upcast to the current version and checked (unknown fields are fine),
    or `Poison`. Only for the types this consumer wants: one it skips is never judged."""
    try:
        return bus_readable(event)
    except contracts.Unreadable as exc:
        raise Poison(exc.kind, exc.detail) from None


# ------------------------------------------------------------------ errors and waits
def is_transient(exc: BaseException) -> bool:
    """Worth retrying in place? Connection trouble and timeouts, yes; a message or a handler
    that is wrong, no. Unknown exceptions count as transient (retried, then DLQ): retrying
    something permanent costs ~31 s on one partition; giving up on something transient
    sends a good event to the DLQ."""
    if isinstance(exc, Poison | PermanentConnectorError | KeyError | ValueError | TypeError):
        return False
    if isinstance(exc, TransientConnectorError | DisconnectionError | SAInterfaceError):
        return True
    if isinstance(exc, OperationalError):
        return True
    if isinstance(exc, DBAPIError):  # IntegrityError, DataError, ProgrammingError: our data
        return bool(exc.connection_invalidated)
    if isinstance(exc, RPCError):  # Temporal (NOT_FOUND is already a success in the handlers)
        return exc.status in (
            RPCStatusCode.UNAVAILABLE,
            RPCStatusCode.DEADLINE_EXCEEDED,
            RPCStatusCode.RESOURCE_EXHAUSTED,
            RPCStatusCode.ABORTED,
            RPCStatusCode.INTERNAL,
            RPCStatusCode.UNKNOWN,
        )
    return True  # ConnectionError, TimeoutError, OSError and anything we don't know


def backoff_s(retry: int, rand: Callable[[], float] = random.random) -> float:
    """The wait before retry `retry` (1..5): equal jitter, half fixed + half random, so a
    crowd of consumers doesn't retry in step, and the total stays ≤ 31 s."""
    step = BACKOFF_S[retry - 1]
    return step / 2 + rand() * step / 2


# ------------------------------------------------------------------ the DLQ message
def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).isoformat(timespec="milliseconds")


def error_text(exc: BaseException) -> str:
    return f"{exc}"[:ERROR_CHARS]


def dlq_headers(
    raw: Raw,
    consumer: str,
    exc: BaseException,
    attempts: int,
    first_failure: dt.datetime,
    last_failure: dt.datetime,
) -> list[tuple[str, bytes]]:
    """The original headers (minus any older `dlq.*`, from an earlier round) + where the
    message came from and why it is here. No stack trace: it can quote anything."""
    kept = [(k, v) for k, v in raw.headers if not k.startswith(DLQ_HEADER)]
    added = {
        "dlq.consumer": consumer,
        "dlq.original.topic": raw.topic,
        "dlq.original.partition": str(raw.partition),
        "dlq.original.offset": str(raw.offset),
        "dlq.original.key": (raw.key or b"").decode("utf-8", errors="replace"),
        "dlq.error.class": type(exc).__name__,
        "dlq.error.kind": exc.kind if isinstance(exc, Poison) else "handler",
        "dlq.error.message": error_text(exc),
        "dlq.attempts": str(attempts),
        "dlq.first.failure": _iso(first_failure),
        "dlq.last.failure": _iso(last_failure),
    }
    return kept + [(k, v.encode()) for k, v in added.items()]


def dlq_key(raw: Raw) -> str:
    """One task per original message, however many consumers dead-lettered it."""
    return f"{raw.topic}:{raw.partition}:{raw.offset}"


async def record_dead_letter(
    sessions: async_sessionmaker[AsyncSession],
    raw: Raw,
    consumer: str,
    exc: BaseException,
    attempts: int,
) -> uuid.UUID | None:
    """One `manual_action` task in the message's tenant (None: no valid tenant header, the
    DLQ and the error log are all there is). A second consumer dead-lettering the same
    message adds its name to the same task."""
    tenant = tenant_of(raw)
    if tenant is None:
        return None
    key = dlq_key(raw)
    headers = header_map(raw.headers)
    event_type = headers.get("event_type") or "unreadable message"
    async with tenant_transaction(sessions, tenant) as s:
        # Consumers of other groups may dead-letter the same message at the same moment.
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": "dlq:" + key}
        )
        task = await s.scalar(
            select(ArTask).where(
                ArTask.kind == ArTaskKind.MANUAL_ACTION, ArTask.details["dlq_key"].astext == key
            )
        )
        if task is not None:
            consumers = sorted({*task.details.get("consumers", []), consumer})
            task.details = {**task.details, "consumers": consumers}
            return task.id
        task = ArTask(
            tenant_id=tenant,
            kind=ArTaskKind.MANUAL_ACTION,
            status=ArTaskStatus.OPEN,
            title=f"An event could not be processed: {event_type}"[:200],
            details={
                "dlq_key": key,
                "consumers": [consumer],
                "event_id": headers.get("id"),
                "event_type": headers.get("event_type"),
                "original_topic": raw.topic,
                "original_partition": raw.partition,
                "original_offset": raw.offset,
                "error_class": type(exc).__name__,
                "error": error_text(exc),
                "attempts": attempts,
                "next_step": (
                    f"An engineer reads it (make dlq-list CONSUMER={consumer}), fixes the cause,"
                    " then replays it (make dlq-replay); the inbox keeps it once."
                ),
            },
            assignee_role=Role.TENANT_ADMIN,
        )
        s.add(task)
        await s.flush()
        return task.id


# ------------------------------------------------------------------ offsets
TP = tuple[str, int]  # (topic, partition)


class OffsetBook:
    """The next offset to commit per partition: done in Postgres, not yet committed in Kafka.
    Kafka's committed offset = the next message to read, so `done(offset)` stores offset + 1."""

    def __init__(self) -> None:
        self._pending: dict[TP, int] = {}

    def done(self, topic: str, partition: int, offset: int) -> None:
        tp = (topic, partition)
        self._pending[tp] = max(self._pending.get(tp, -1), offset + 1)

    def pending(self, partitions: Iterable[TP] | None = None) -> dict[TP, int]:
        if partitions is None:
            return dict(self._pending)
        wanted = set(partitions)
        return {tp: o for tp, o in self._pending.items() if tp in wanted}

    def committed(self, offsets: Mapping[TP, int]) -> None:
        """Forget what was committed (unless a later message on it is done meanwhile)."""
        for tp, o in offsets.items():
            if self._pending.get(tp) == o:
                del self._pending[tp]

    def forget(self, partitions: Iterable[TP]) -> None:
        """Partitions lost to another member: their pending offsets can't be committed."""
        for tp in partitions:
            self._pending.pop(tp, None)


# ------------------------------------------------------------------ the transport's surface
class Source(Protocol):
    """What the loop needs from a Kafka consumer (the real one: `kafka_run.KafkaSource`)."""

    async def next(self, timeout_s: float) -> Raw | None: ...

    async def commit(self, offsets: Mapping[TP, int]) -> None:
        """Commit synchronously; raise if the broker refused."""

    async def pause(self) -> None:
        """Stop fetching every assigned partition (polling goes on: the group membership)."""

    async def resume(self) -> None:
        """Fetch every assigned partition again, from where the loop left each one."""

    async def rewind(self, raw: Raw) -> None:
        """Put a message back: the next fetch of its partition starts at it again."""


class Sink(Protocol):
    """Publishes one message and returns only once the broker acknowledged it (acks=all)."""

    async def publish(
        self, topic: str, key: bytes | None, value: bytes | None, headers: list[tuple[str, bytes]]
    ) -> None: ...


# ------------------------------------------------------------------ dev-only fault injection
@dataclass(frozen=True, slots=True)
class Faults:
    """`CASHFLOW_KAFKA_FAULT` (dev and test only; refused in prod), for the 5.3 proof:

        crash_before_db   exit inside the tenant transaction, after the work, before COMMIT
        crash_after_db    exit after the Postgres COMMIT, before the Kafka offset commit
        transient:N       the ERP writer's ERP is "down" for its first N calls (then fine)
        unattributed:N    its first N calls time out with an error no breaker claims (5.5: the
                          5.3 road, retries then the DLQ, for the replay proof)
        erp_down_file:P   the ERP writer's ERP is "down" while the file P exists (5.5 chaos
                          drill: an outage of a chosen length, switched from outside)

    `CASHFLOW_KAFKA_FAULT_CONSUMER` (default `erp-writer`) and `CASHFLOW_KAFKA_FAULT_EVENT`
    (an event id; default any) narrow where a crash fires."""

    crash_before_db: bool = False
    crash_after_db: bool = False
    erp_failures: int = 0
    erp_unattributed: bool = False  # the failures are TimeoutError, not TransientConnectorError
    erp_down_file: str | None = None
    consumer: str = "erp-writer"
    event_id: uuid.UUID | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str], app_env: AppEnv) -> Faults:
        spec = env.get("CASHFLOW_KAFKA_FAULT", "").strip()
        if not spec:
            return cls()
        if app_env is AppEnv.PROD:
            raise RuntimeError("CASHFLOW_KAFKA_FAULT is for dev and test only")
        consumer = env.get("CASHFLOW_KAFKA_FAULT_CONSUMER", "erp-writer")
        raw_event = env.get("CASHFLOW_KAFKA_FAULT_EVENT", "").strip()
        event = uuid.UUID(raw_event) if raw_event else None
        if spec == "crash_before_db":
            return cls(crash_before_db=True, consumer=consumer, event_id=event)
        if spec == "crash_after_db":
            return cls(crash_after_db=True, consumer=consumer, event_id=event)
        if spec.startswith("transient:"):
            return cls(erp_failures=int(spec.split(":", 1)[1]), consumer=consumer)
        if spec.startswith("unattributed:"):
            n = int(spec.split(":", 1)[1])
            return cls(erp_failures=n, erp_unattributed=True, consumer=consumer)
        if spec.startswith("erp_down_file:"):
            return cls(erp_down_file=spec.split(":", 1)[1], consumer=consumer)
        raise ValueError(f"unknown CASHFLOW_KAFKA_FAULT {spec!r}")

    def hits(self, consumer: str, event: Event) -> bool:
        return consumer == self.consumer and self.event_id in (None, event.event_id)


def crash(where: str) -> None:
    """A hard exit, as a killed process: no cleanup, no offset commit, no rollback message."""
    log.error("injected crash", extra={"where": where})
    for handler in logging.getLogger().handlers:
        handler.flush()
    sys.stdout.flush()
    os._exit(CRASH_EXIT)


# ------------------------------------------------------------------ the loop
async def stopped_during(stop: asyncio.Event, seconds: float) -> bool:
    """Wait `seconds`, or less if a stop comes; True = stopped."""
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        return False
    return True


Outcome = str  # "done" | "duplicate" | "skipped" | "dlq" | "stopped" | "lost"


class ConsumerLoop:
    """One consumer group's loop: one message at a time, offsets committed after Postgres."""

    def __init__(
        self,
        handler: Handler,
        wanted: frozenset[str],
        sessions: async_sessionmaker[AsyncSession],
        source: Source,
        sink: Sink,
        stop: asyncio.Event,
        *,
        faults: Faults | None = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        rand: Callable[[], float] = random.random,
        on_crash: Callable[[str], None] = crash,
        pause: Callable[[asyncio.Event, float], Awaitable[bool]] | None = None,
        dependency_breakers: Mapping[Dependency, CircuitBreaker] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        poll_s: float = 1.0,
    ) -> None:
        self.handler, self.wanted, self.sessions = handler, wanted, sessions
        self.source, self.sink, self.stop = source, sink, stop
        self.faults = faults or Faults()
        self.clock, self.rand, self.on_crash = clock, rand, on_crash
        self.pause = pause or stopped_during
        self.book = OffsetBook()
        self.name = handler.name
        self.breakers = dict(breakers() if dependency_breakers is None else dependency_breakers)
        self.monotonic, self.poll_s = monotonic, poll_s
        self._paused_at: float | None = None  # monotonic time the pause began
        self._held: TP | None = None  # the partition of the message held during a pause
        self._held_lost = False  # a rebalance took it: the next owner redoes it

    async def run(self, poll_s: float = 1.0) -> None:
        """Until stopped; a stop lets the message in hand finish first (graceful)."""
        while not self.stop.is_set():
            raw = await self.source.next(poll_s)
            if raw is not None:
                await self.handle(raw)

    async def handle(self, raw: Raw) -> Outcome:
        where = {
            "consumer": self.name,
            "topic": raw.topic,
            "partition": raw.partition,
            "offset": raw.offset,
        }
        try:
            event = parse(raw)
            if event.event_type not in self.wanted:
                return await self._commit(raw, "skipped", where)
            event = readable(event)
        except Poison as exc:
            now = self.clock()
            if not await self._dead_letter(raw, exc, 1, now, now):
                return "stopped"
            return await self._commit(raw, "dlq", where)
        where |= {"event": str(event.event_id), "event_type": event.event_type}
        first: dt.datetime | None = None
        attempt = 1
        while True:
            try:
                fresh = await process(
                    self.sessions, self.handler, replace(event, attempt=attempt), self._hook(event)
                )
            except Exception as exc:
                now = self.clock()
                first = first or now
                down = dependency_of(exc) if is_transient(exc) else None
                breaker = self.breakers.get(down) if down is not None else None
                if breaker is not None and down is not None:
                    breaker.record_failure()
                    if breaker.state is not BreakerState.CLOSED:
                        # The system is down, not the message: wait for it, don't count this.
                        held = await self._wait_for(down, breaker, raw, where, exc)
                        if held is not None:
                            return held
                        continue  # the half-open probe: the same message, the same attempt
                if not is_transient(exc) or attempt >= MAX_ATTEMPTS:
                    log.error(
                        "kafka message failed: to the DLQ",
                        extra=where | {"attempt": attempt, "error": type(exc).__name__},
                    )
                    if not await self._dead_letter(raw, exc, attempt, first, now):
                        return "stopped"
                    for b in self.breakers.values():  # a probe that ended in the DLQ
                        b.release()
                    await self._resume(where)
                    return await self._commit(raw, "dlq", where | {"attempt": attempt})
                wait = backoff_s(attempt, self.rand)
                log.warning(
                    "kafka message failed: retrying in place",
                    extra=where
                    | {"attempt": attempt, "error": error_text(exc), "wait_s": round(wait, 2)},
                )
                if await self._stopped_during(wait):
                    return "stopped"  # not committed: redelivered to whoever owns it next
                attempt += 1
                continue
            for b in self.breakers.values():
                b.record_success()
            await self._resume(where)
            if self.faults.crash_after_db and self.faults.hits(self.name, event):
                self.on_crash("after the Postgres commit, before the offset commit")
            outcome = "done" if fresh else "duplicate"
            return await self._commit(raw, outcome, where | {"attempt": attempt})

    def _hook(self, event: Event) -> BeforeCommit | None:
        if not (self.faults.crash_before_db and self.faults.hits(self.name, event)):
            return None

        async def crash_inside(s: AsyncSession, fresh: bool) -> None:
            del s, fresh  # inside the transaction: nothing of this message is committed
            self.on_crash("inside the transaction, before the Postgres commit")

        return crash_inside

    async def _stopped_during(self, seconds: float) -> bool:
        return await self.pause(self.stop, seconds)

    # ---------------------------------------------------------- a dependency down (5.5)
    async def _wait_for(
        self,
        down: Dependency,
        breaker: CircuitBreaker,
        raw: Raw,
        where: dict[str, Any],
        exc: BaseException,
    ) -> Outcome | None:
        """Paused until the breaker lets one trial through. None = probe now with the held
        message; "stopped" / "lost" = give it up uncommitted (redelivered later, the inbox
        keeps its effect once)."""
        if self._paused_at is None:
            self._paused_at = self.monotonic()
            self._held, self._held_lost = (raw.topic, raw.partition), False
            await self.source.pause()
            log.warning(
                "consumer paused: dependency down",
                extra=where | {"dependency": str(down), "error": error_text(exc)},
            )
        while True:
            if self.stop.is_set():
                return "stopped"
            if self._held_lost:
                await self._resume(where, lost=True)
                return "lost"
            if breaker.allow():
                log.info("dependency probe", extra=where | {"dependency": str(down)})
                return None
            stray = await self.source.next(self.poll_s)  # keeps the group membership
            if stray is not None:  # a partition assigned during the pause: put it back
                await self.source.rewind(stray)
                await self.source.pause()

    async def _resume(self, where: dict[str, Any], lost: bool = False) -> None:
        if self._paused_at is None:
            return
        paused_s = round(self.monotonic() - self._paused_at, 1)
        self._paused_at, self._held = None, None
        await self.source.resume()
        log.warning(
            "consumer resumed",
            extra=where | {"paused_s": paused_s, "held_message": "lost" if lost else "done"},
        )

    async def _commit(self, raw: Raw, outcome: Outcome, where: dict[str, Any]) -> Outcome:
        """The offset after the message, synchronously. A refused commit (a rebalance took the
        partition) is only logged: the new owner gets the message again and the inbox skips
        it; the pending offset is retried with the next message or on revoke."""
        self.book.done(raw.topic, raw.partition, raw.offset)
        offsets = self.book.pending([(raw.topic, raw.partition)])
        try:
            await self.source.commit(offsets)
        except Exception as exc:
            log.warning("kafka offset commit failed", extra=where | {"error": error_text(exc)})
        else:
            self.book.committed(offsets)
        log.info("kafka message handled", extra=where | {"outcome": outcome})
        return outcome

    async def _dead_letter(
        self,
        raw: Raw,
        exc: BaseException,
        attempts: int,
        first: dt.datetime,
        last: dt.datetime,
    ) -> bool:
        """Publish to the DLQ (retried until Kafka takes it: the offset must not move before
        the message is safe somewhere), then the task. False: stopped before it was safe."""
        headers = dlq_headers(raw, self.name, exc, attempts, first, last)
        retry = 0
        while True:
            try:
                await self.sink.publish(dlq_topic(self.name), raw.key, raw.value, headers)
                break
            except Exception as publish_error:
                retry = min(retry + 1, len(BACKOFF_S))
                log.error(
                    "DLQ publish failed: retrying",
                    extra={"consumer": self.name, "error": error_text(publish_error)},
                )
                if await self._stopped_during(backoff_s(retry, self.rand)):
                    return False
        try:
            task = await record_dead_letter(self.sessions, raw, self.name, exc, attempts)
        except Exception as task_error:  # the DLQ holds it; `make dlq-list` shows it
            log.error(
                "DLQ task not written",
                extra={"consumer": self.name, "error": error_text(task_error)},
            )
            task = None
        log.error(
            "kafka message dead-lettered",
            extra={
                "consumer": self.name,
                "topic": raw.topic,
                "partition": raw.partition,
                "offset": raw.offset,
                "error_class": type(exc).__name__,
                "task": str(task) if task else None,
            },
        )
        return True

    # Rebalance (called by the transport from the client's callbacks).
    async def revoked(self, partitions: Iterable[TP]) -> dict[TP, int]:
        """Partitions about to go to another member: what's done must be committed now, and
        only that (the message in hand isn't done: the next owner redoes it, the inbox skips
        its effect if it got that far). Returns the offsets for the transport to commit."""
        parts = list(partitions)
        if self._held in parts:
            self._held_lost = True
        offsets = self.book.pending(parts)
        self.book.forget(parts)
        return offsets

    def lost(self, partitions: Iterable[TP]) -> None:
        """Partitions already gone (session timeout): nothing can be committed for them."""
        parts = list(partitions)
        if self._held in parts:
            self._held_lost = True
        self.book.forget(parts)


def flaky_opener(open_erp: OpenErp, failures: int, unattributed: bool = False) -> OpenErp:
    """`transient:N`: the ERP is "down" for the first N opens (as a 5xx or a timeout would
    be), then the real opener answers. The ERP writer's own code runs unchanged."""
    calls = 0

    async def open_erp_flaky(s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector | None:
        nonlocal calls
        calls += 1
        if calls <= failures:
            if unattributed:
                raise TimeoutError(f"injected: a call timed out ({calls}/{failures})")
            raise TransientConnectorError(f"injected: the ERP is unavailable ({calls}/{failures})")
        return await open_erp(s, tenant_id)

    return open_erp_flaky


def outage_opener(open_erp: OpenErp, flag: Path) -> OpenErp:
    """`erp_down_file:P`: every open fails as a 5xx would while `flag` exists (the 5.5 drill
    creates it to start the outage and deletes it to end it)."""

    async def open_erp_during_outage(s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector | None:
        if flag.exists():
            raise TransientConnectorError("injected: the ERP is unavailable (outage)")
        return await open_erp(s, tenant_id)

    return open_erp_during_outage
