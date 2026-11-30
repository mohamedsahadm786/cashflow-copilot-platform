"""The `collections` consumer: what happens elsewhere reaches the collection cases
(phase 4.1; BLUEPRINT 10.5; the 2.3b outbox → signal pattern).

    ar.payment.applied                    →  `payment_applied` to the invoice's case
    ar.dispute.opened / .decided /
      .resolved / .saga_failed            →  `dispute_changed` to the dispute's invoice's case
    sales_hold.opened / .released         →  `sales_hold` to every running case of the customer
    ar.email.facts_extracted (valid)      →  a promise to pay recorded (`record_promise`), then
                                             `promise_to_pay` to each case it pauses
    ar.outbound_message.decided           →  `approval` to the reminder's case
    collection.case_closed (by a person) /
      collection.step_skipped             →  `case_changed` to the case
    einvoice.rejected / einvoice.accepted →  `case_changed` to the invoice's case (4.3: the
                                             case pauses on a rejection, resumes on AP)
    collection.reminder_requested         →  `case_changed` (4.4: an MCP client asked for the
                                             due reminder; the case drafts it, a person approves)

Each signal only says "look again" and carries the event id (the workflow ignores a repeat);
the case's `evaluate` reads the rows. The promise is written **in the event's tenant
transaction** (the bus's inbox row makes a redelivery skip it), then the signal is sent. No
workflow to signal (Temporal NOT_FOUND: no case for that invoice, or it has ended) is a
success, as for the signaller.

"Today" (for the promise's dates) is the injected clock's UAE date.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from cashflow.collections.case import ENDED, collection_workflow_id, record_promise
from cashflow.crm.holds import uae_today
from cashflow.db.models.collections import CollectionCase
from cashflow.db.models.search import Dispute
from cashflow.events.bus import Event
from cashflow.workflows.types import CaseChanged

SIGNAL_TIMEOUT = timedelta(seconds=10)
DISPUTE_EVENTS = frozenset(
    {"ar.dispute.opened", "ar.dispute.decided", "ar.dispute.resolved", "ar.dispute.saga_failed"}
)
EVENTS = frozenset(
    {
        "ar.payment.applied",
        *DISPUTE_EVENTS,
        "sales_hold.opened",
        "sales_hold.released",
        "ar.email.facts_extracted",
        "ar.outbound_message.decided",
        "collection.case_closed",
        "collection.step_skipped",
        "collection.reminder_requested",
        "einvoice.rejected",
        "einvoice.accepted",
    }
)


class CollectionsRelay:
    name = "collections"

    def __init__(self, client: Client, today: Callable[[], dt.date] = uae_today) -> None:
        self._client, self._today = client, today

    async def handle(self, s: AsyncSession, event: Event) -> None:
        tenant, eid, kind = str(event.tenant_id), str(event.event_id), event.event_type
        signal: str | None = None
        invoices: list[str] = []
        if kind == "ar.payment.applied":
            signal, invoices = "payment_applied", [event.payload["invoice_id"]]
        elif kind in DISPUTE_EVENTS:
            invoice_id = await s.scalar(
                select(Dispute.invoice_id).where(
                    Dispute.id == uuid.UUID(event.payload["dispute_id"])
                )
            )
            signal, invoices = "dispute_changed", [str(invoice_id)] if invoice_id else []
        elif kind in ("sales_hold.opened", "sales_hold.released"):
            rows = await s.scalars(
                select(CollectionCase.invoice_id).where(
                    CollectionCase.customer_id == uuid.UUID(event.payload["customer_id"]),
                    CollectionCase.status.not_in(ENDED),
                )
            )
            signal, invoices = "sales_hold", [str(i) for i in rows]
        elif kind == "ar.email.facts_extracted":
            if event.payload.get("is_valid"):
                done = await record_promise(
                    s, event.tenant_id, uuid.UUID(event.payload["email_id"]), self._today()
                )
                signal, invoices = "promise_to_pay", list(done.invoice_ids)
        elif kind == "ar.outbound_message.decided":
            case_id = event.payload.get("collection_case_id")
            if case_id:
                case_invoice = await s.scalar(
                    select(CollectionCase.invoice_id).where(CollectionCase.id == uuid.UUID(case_id))
                )
                signal, invoices = "approval", [str(case_invoice)] if case_invoice else []
        elif kind in (
            "collection.step_skipped",
            "collection.reminder_requested",
            "einvoice.rejected",
            "einvoice.accepted",
        ) or (kind == "collection.case_closed" and event.payload.get("by") == "person"):
            signal, invoices = "case_changed", [event.payload["invoice_id"]]
        if signal is None:
            return
        for target in invoices:
            await self._signal(collection_workflow_id(tenant, target), signal, eid)

    async def _signal(self, workflow_id: str, signal: str, event_id: str) -> Any:
        handle = self._client.get_workflow_handle(workflow_id)
        try:
            await handle.signal(signal, CaseChanged(event_id), rpc_timeout=SIGNAL_TIMEOUT)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise  # Temporal down or slow: retried (2 s, 10 s), then `dead`
