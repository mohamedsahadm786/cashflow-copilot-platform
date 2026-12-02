"""The Postgres-mode event bus (`EVENTS_BACKEND=postgres`, BLUEPRINT 10.3; approved 19 Nov 2026).

    dispatch_once(sessionmaker)            the outbox poller's step: events → deliveries
    consume_once(sessionmaker, handler)    one consumer's step: deliveries → its handler

**Who gets what:** `CONSUMERS` names each consumer and the event types it wants. The poller
writes one `event_deliveries` row per (consumer, event); an event nobody wants is just marked
dispatched. In Kafka mode (5.3, `kafka_consumers.py`) topics and consumer groups do the same,
and the handlers are the same code: both transports call `process` below (inbox + handler in
one tenant transaction).

**A delivery's life** (values approved 19 Nov 2026):
1. claimed by its consumer: `attempts + 1`, leased for 60 s (`next_attempt_at = now + 60 s`);
2. handled in **one tenant transaction**: `inbox` insert first (already there → a duplicate:
   skip the work), the handler, `status = done`;
3. on an error: the transaction rolls back; a new one records it. After attempt 1 wait 2 s,
   after attempt 2 wait 10 s, after attempt 3 the row is `dead` (logged as an error). A payload
   it can't read (5.4: an unknown schema version, no upcaster, or it breaks its schema) is
   `dead` at once;
4. a consumer that dies mid-way: the lease runs out and the row is claimed again.

Handlers that call outside systems (Temporal, Odoo) must be safe to repeat: the call can
succeed and the commit still fail. The signaller's signal carries the event id, and the
workflow ignores an id it has seen.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Protocol

from sqlalchemy import func, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import DeliveryStatus
from cashflow.db.models.ledger import EventDelivery, Inbox
from cashflow.events import contracts
from cashflow.events.outbox import TRACE_KEY
from cashflow.observability import tracing
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

# consumer name → the event types it handles (BLUEPRINT 10.5). Built so far:
CONSUMERS: dict[str, frozenset[str]] = {
    "erp-writer": frozenset({"ar.payment.applied"}),  # 2.3d: the payment into the ERP
    # 2.3b: wake the line's workflow; 3.7: wake a dispute's triage or credit-note saga.
    "signaller": frozenset(
        {"ar.payment.applied", "ar.dispute.decided", "ar.outbound_message.decided"}
    ),
    # 4.1: wake the invoice's CollectionCase (payments, disputes, sales holds, a promise to
    # pay, a decision on a reminder, a person's stop or skip). `cashflow.collections.relay`.
    "collections": frozenset(
        {
            "ar.payment.applied",
            "ar.dispute.opened",
            "ar.dispute.decided",
            "ar.dispute.resolved",
            "ar.dispute.saga_failed",
            "sales_hold.opened",
            "sales_hold.released",
            "ar.email.facts_extracted",
            "ar.outbound_message.decided",
            "collection.case_closed",
            "collection.step_skipped",
            # 4.4: an MCP client asked for the due reminder (`request_reminder`).
            "collection.reminder_requested",
            # 4.3: an e-invoice rejected (pause) or accepted (resume).
            "einvoice.rejected",
            "einvoice.accepted",
        }
    ),
}

DISPATCH_BATCH = 100  # outbox rows per poller step (BLUEPRINT 10.3)
CLAIM_BATCH = 20  # deliveries per consumer step
LEASE_S = 60  # a claimed delivery is hidden this long; a handler must finish well before
MAX_ATTEMPTS = 3
RETRY_WAITS = (timedelta(seconds=2), timedelta(seconds=10))  # after attempt 1, after 2


def routes() -> dict[str, list[str]]:
    """event type → the consumers that want it (the poller's `p_routes`)."""
    out: dict[str, list[str]] = {}
    for consumer, types in sorted(CONSUMERS.items()):
        for t in types:
            out.setdefault(t, []).append(consumer)
    return out


@dataclass(frozen=True, slots=True)
class Event:
    event_id: uuid.UUID
    tenant_id: uuid.UUID
    event_type: str
    payload: dict[str, Any]
    attempt: int  # 1 = the first try
    schema_version: int = 1  # the payload's version as written (5.4); handlers see the current


def readable(event: Event) -> Event:
    """The event with its payload at the current schema version, checked (5.4, ADR-035).
    Raises `contracts.Unreadable` (unknown version, no upcaster, breaks its schema)."""
    payload = contracts.read_payload(event.event_type, event.schema_version, event.payload)
    current = contracts.current_version(event.event_type)
    return replace(event, payload=payload, schema_version=current)


class Handler(Protocol):
    name: str

    async def handle(self, s: AsyncSession, event: Event) -> None:
        """Do the work inside the event's tenant transaction (the inbox row is already in)."""


async def dispatch_once(
    sessionmaker: async_sessionmaker[AsyncSession], limit: int = DISPATCH_BATCH
) -> int:
    """Turn up to `limit` undispatched events into deliveries; returns how many events."""
    async with sessionmaker() as s, s.begin():
        n = await s.scalar(
            text("SELECT outbox_dispatch(:n, CAST(:routes AS jsonb))"),
            {"n": limit, "routes": json.dumps(routes())},
        )
    return int(n or 0)


async def consume_once(
    sessionmaker: async_sessionmaker[AsyncSession],
    handler: Handler,
    limit: int = CLAIM_BATCH,
    lease_s: int = LEASE_S,
) -> int:
    """Claim and handle up to `limit` due deliveries; returns how many were claimed."""
    async with sessionmaker() as s, s.begin():
        rows = (
            await s.execute(
                text("SELECT * FROM event_deliveries_claim(:c, :n, :l)"),
                {"c": handler.name, "n": limit, "l": lease_s},
            )
        ).all()
    for r in rows:
        event = Event(
            r.event_id, r.tenant_id, r.event_type, r.payload, r.attempts, r.schema_version
        )
        try:
            # 5.4: an older version upcast to the current one, then checked (unknown fields ok)
            await _handle(sessionmaker, handler, readable(event))
        except Exception as exc:  # any failure is recorded, then retried or dead
            await _failed(sessionmaker, handler.name, event, exc)
    return len(rows)


def _this(consumer: str, event_id: uuid.UUID) -> Any:
    return (EventDelivery.consumer == consumer) & (EventDelivery.event_id == event_id)


# Runs inside the event's tenant transaction, after the handler (or the skip), before commit.
BeforeCommit = Callable[[AsyncSession, bool], Awaitable[None]]


async def process(
    sessionmaker: async_sessionmaker[AsyncSession],
    handler: Handler,
    event: Event,
    before_commit: BeforeCommit | None = None,
) -> bool:
    """The one road for both backends (5.3): in **one tenant transaction**, insert the inbox
    row `(consumer, event_id)`; if it was already there this is a redelivery, so the work is
    skipped; otherwise run the handler. `before_commit(session, fresh)` adds the transport's own
    bookkeeping to the same transaction (Postgres mode: the delivery is `done`). Returns
    whether the work ran (False: a duplicate). Raises whatever the handler raises: the
    transaction rolls back, the inbox row with it, so a retry runs the work again."""
    carrier = event.payload.get(TRACE_KEY)
    attributes = {
        "cashflow.tenant_id": str(event.tenant_id),
        "cashflow.event_id": str(event.event_id),
        "cashflow.consumer": handler.name,
        "messaging.operation.type": "process",
    }
    # The consumer's span joins the trace the event was written in (2.5).
    with tracing.continued(f"consume {event.event_type}", carrier, attributes):
        async with tenant_transaction(sessionmaker, event.tenant_id) as s:
            fresh = await s.scalar(
                insert(Inbox)
                .values(tenant_id=event.tenant_id, consumer=handler.name, event_id=event.event_id)
                .on_conflict_do_nothing()
                .returning(Inbox.event_id)
            )
            if fresh is not None:  # None: already handled once (a redelivery): skip the work
                await handler.handle(s, event)
            if before_commit is not None:
                await before_commit(s, fresh is not None)
    return fresh is not None


async def _handle(
    sessionmaker: async_sessionmaker[AsyncSession], handler: Handler, event: Event
) -> None:
    async def delivered(s: AsyncSession, _fresh: bool) -> None:
        await s.execute(
            update(EventDelivery)
            .where(_this(handler.name, event.event_id))
            .values(status=DeliveryStatus.DONE, done_at=func.now(), last_error=None)
        )

    await process(sessionmaker, handler, event, delivered)


async def _failed(
    sessionmaker: async_sessionmaker[AsyncSession], consumer: str, event: Event, exc: Exception
) -> None:
    # The class and a short message only: payloads never hold secrets, but errors from
    # outside libraries can quote anything.
    error = f"{type(exc).__name__}: {exc}"[:500]
    # An unreadable payload (unknown version, no upcaster, breaks its schema) never improves.
    dead = event.attempt >= MAX_ATTEMPTS or isinstance(exc, contracts.Unreadable)
    values: dict[str, Any] = {"last_error": error}
    if dead:
        values["status"] = DeliveryStatus.DEAD
    else:
        values["next_attempt_at"] = func.now() + RETRY_WAITS[event.attempt - 1]
    async with tenant_transaction(sessionmaker, event.tenant_id) as s:
        await s.execute(update(EventDelivery).where(_this(consumer, event.event_id)).values(values))
    extra = {"consumer": consumer, "event": str(event.event_id), "attempt": event.attempt}
    if dead:
        log.error("event delivery dead", extra=extra | {"error": error})
    else:
        log.warning("event delivery failed, will retry", extra=extra | {"error": error})
