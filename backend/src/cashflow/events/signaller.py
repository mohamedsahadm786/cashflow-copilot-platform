"""The `signaller` consumer: tells waiting workflows that something changed (BLUEPRINT 10.5).

    ar.payment.applied  →  signal `line_changed(event_id)` to `{t}:bankline:{bank line}`

The money already moved in the API's transaction (option A); the signal only wakes the
line's `CashApplication`, which re-reads the line and ends. Why through the outbox and not
straight from the API? Signalling after the commit would be a second write: a crash between
the two leaves the workflow waiting for a signal that never comes. The outbox row commits
with the change, so the signal is guaranteed to be sent at least once.

**No workflow to signal** (Temporal answers NOT_FOUND) is a success, not an error: the line
was auto-applied, matched inline (`WORKFLOWS_BACKEND=inline`), or its workflow has already
ended. One payment over two invoices gives two events, so two signals: the workflow simply
looks twice.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from cashflow.events.bus import Event
from cashflow.workflows.bank import CashApplication, line_workflow_id
from cashflow.workflows.types import LineChanged

SIGNAL_TIMEOUT = timedelta(seconds=10)  # well inside the delivery lease (60 s)


class Signaller:
    name = "signaller"

    def __init__(self, client: Client) -> None:
        self._client = client

    async def handle(self, s: AsyncSession, event: Event) -> None:
        if event.event_type == "ar.payment.applied":
            workflow_id = line_workflow_id(str(event.tenant_id), event.payload["bank_line_id"])
            await self._signal(workflow_id, str(event.event_id))

    async def _signal(self, workflow_id: str, event_id: str) -> None:
        handle = self._client.get_workflow_handle_for(CashApplication.run, workflow_id)
        try:
            await handle.signal(
                CashApplication.line_changed, LineChanged(event_id), rpc_timeout=SIGNAL_TIMEOUT
            )
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise  # Temporal down or slow: retried (2 s, 10 s), then `dead`
