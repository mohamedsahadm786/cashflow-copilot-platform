"""The `signaller` consumer: tells waiting workflows that something changed (BLUEPRINT 10.5).

    ar.payment.applied            →  `line_changed(event_id)` to `{t}:bankline:{bank line}`
    ar.dispute.decided            →  `approval(event_id)` to `{t}:dispute:{dispute}` (3.7)
    ar.outbound_message.decided   →  `approval(event_id)` to `{t}:creditnote:{dispute}` (3.7)

The money already moved in the API's transaction (option A); the signal only wakes the
line's `CashApplication`, which re-reads the line and ends. Why through the outbox and not
straight from the API? Signalling after the commit would be a second write: a crash between
the two leaves the workflow waiting for a signal that never comes. The outbox row commits
with the change, so the signal is guaranteed to be sent at least once.

**No workflow to signal** (Temporal answers NOT_FOUND) is a success, not an error: the line
was auto-applied, matched inline (`WORKFLOWS_BACKEND=inline`), or its workflow has already
ended. One payment over two invoices gives two events, so two signals: the workflow simply
looks twice. (3.7) BLUEPRINT planned to relay `ar.approval.recorded`; a decision that
ends in a manual task writes no approval row, and the approval's payload has no dispute
id, so the dispute and message decisions announce themselves instead (`ar.*.decided`).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from cashflow.events.bus import Event
from cashflow.workflows.bank import CashApplication, line_workflow_id
from cashflow.workflows.credit_notes import CreditNoteSaga, credit_note_workflow_id
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.types import DecisionChanged, LineChanged

SIGNAL_TIMEOUT = timedelta(seconds=10)  # well inside the delivery lease (60 s)


class Signaller:
    name = "signaller"

    def __init__(self, client: Client) -> None:
        self._client = client

    async def handle(self, s: AsyncSession, event: Event) -> None:
        tenant, eid = str(event.tenant_id), str(event.event_id)
        if event.event_type == "ar.payment.applied":
            workflow_id = line_workflow_id(tenant, event.payload["bank_line_id"])
            await self._signal(workflow_id, CashApplication.line_changed, LineChanged(eid))
        elif event.event_type == "ar.dispute.decided":
            workflow_id = dispute_workflow_id(tenant, event.payload["dispute_id"])
            await self._signal(workflow_id, DisputeTriage.approval, DecisionChanged(eid))
        elif event.event_type == "ar.outbound_message.decided":
            if not event.payload.get("dispute_id"):
                return  # 4.1: a collection reminder; the `collections` consumer wakes its case
            workflow_id = credit_note_workflow_id(tenant, event.payload["dispute_id"])
            await self._signal(workflow_id, CreditNoteSaga.approval, DecisionChanged(eid))

    async def _signal(self, workflow_id: str, signal: Any, arg: object) -> None:
        handle = self._client.get_workflow_handle(workflow_id)
        try:
            await handle.signal(signal, arg, rpc_timeout=SIGNAL_TIMEOUT)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise  # Temporal down or slow: retried (2 s, 10 s), then `dead`
