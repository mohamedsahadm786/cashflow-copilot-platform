"""Write a domain event into the outbox, in the caller's transaction (ADR-006, BLUEPRINT 10).

The event commits or rolls back together with the change it describes, so there is never a
"saved but not announced" or "announced but not saved" state. The poller (or Debezium)
publishes the row later and wraps it in the envelope of section 10.1.

5.4 (ADR-035): the payload is checked against its type's **current** schema version
(`events/schemas/<type>/v<N>.json`, strict: no field the schema doesn't name) before it is
written, and the row carries that version. A payload that breaks its own contract raises
`InvalidEvent` and the caller's transaction rolls back: a producer bug never reaches a consumer.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.models.ledger import Outbox
from cashflow.events import contracts
from cashflow.observability import tracing

TRACE_KEY = "_trace"


async def add_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    event_type: str,
    aggregate_type: str,
    aggregate_id: uuid.UUID,
    payload: dict[str, Any],
) -> uuid.UUID:
    """Queue one event; returns its event_id. Payloads must never hold secrets.

    `_trace` (2.5): the W3C `traceparent` of the request that wrote the event, so the
    consumer's work joins the same trace. Absent when tracing is off. A reserved key, added
    after the schema check."""
    version = contracts.validate_produced(event_type, payload)
    if carrier := tracing.inject():
        payload = {**payload, TRACE_KEY: carrier}
    row = Outbox(
        tenant_id=tenant_id,
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        # Per-entity ordering: every event about one item lands on the same partition.
        partition_key=f"{tenant_id}:{aggregate_id}",
        schema_version=version,
        payload=payload,
    )
    session.add(row)
    await session.flush()
    return row.id
