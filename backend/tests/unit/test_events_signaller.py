"""The signaller and the routing table, with a fake Temporal client (no database, no server)."""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from cashflow.events.bus import CONSUMERS, Event, routes
from cashflow.events.signaller import Signaller
from cashflow.workflows.types import DecisionChanged, LineChanged

TENANT = uuid.UUID("7d3c0c7e-0000-4000-8000-000000000001")
LINE = "01a1f510-0d41-7fc2-bcf7-db29a7adfdcb"


class FakeHandle:
    def __init__(self, client: FakeClient, workflow_id: str) -> None:
        self.client, self.id = client, workflow_id

    async def signal(self, signal: Any, arg: LineChanged | DecisionChanged, **_: Any) -> None:
        if self.client.error is not None:
            raise self.client.error
        self.client.sent.append((self.id, signal.__name__, arg.event_id))


class FakeClient:
    def __init__(self, error: RPCError | None = None) -> None:
        self.error, self.sent = error, cast(list[tuple[str, str, str]], [])

    def get_workflow_handle(self, workflow_id: str) -> FakeHandle:
        return FakeHandle(self, workflow_id)


def applied(event_id: uuid.UUID | None = None) -> Event:
    payload = {"bank_line_id": LINE, "invoice_number": "INV-2026-0090"}
    return Event(event_id or uuid.uuid4(), TENANT, "ar.payment.applied", payload, 1)


async def signal_with(client: FakeClient, event: Event) -> None:
    await Signaller(cast(Client, client)).handle(cast(Any, None), event)


async def test_a_payment_wakes_its_lines_workflow_with_the_event_id() -> None:
    client, event_id = FakeClient(), uuid.uuid4()
    await signal_with(client, applied(event_id))
    assert client.sent == [(f"{TENANT}:bankline:{LINE}", "line_changed", str(event_id))]


async def test_no_workflow_to_signal_is_fine() -> None:
    # An auto-applied line, inline mode, or a workflow that already ended.
    gone = RPCError("workflow not found", RPCStatusCode.NOT_FOUND, b"")
    await signal_with(FakeClient(gone), applied())


async def test_temporal_down_is_an_error_so_the_delivery_is_retried() -> None:
    down = RPCError("connection refused", RPCStatusCode.UNAVAILABLE, b"")
    with pytest.raises(RPCError):
        await signal_with(FakeClient(down), applied())


async def test_other_events_are_ignored() -> None:
    client = FakeClient()
    await signal_with(client, Event(uuid.uuid4(), TENANT, "ar.invoice.synced", {}, 1))
    assert client.sent == []


async def test_a_dispute_decision_wakes_its_triage() -> None:
    # 3.7: a person decided (final, step 1, or a manual task): "look again".
    client, event_id, dispute = FakeClient(), uuid.uuid4(), str(uuid.uuid4())
    event = Event(event_id, TENANT, "ar.dispute.decided", {"dispute_id": dispute}, 1)
    await signal_with(client, event)
    assert client.sent == [(f"{TENANT}:dispute:{dispute}", "approval", str(event_id))]


async def test_a_reply_decision_wakes_the_credit_note_saga() -> None:
    client, event_id, dispute = FakeClient(), uuid.uuid4(), str(uuid.uuid4())
    payload = {"message_id": str(uuid.uuid4()), "dispute_id": dispute, "status": "approved"}
    await signal_with(client, Event(event_id, TENANT, "ar.outbound_message.decided", payload, 1))
    assert client.sent == [(f"{TENANT}:creditnote:{dispute}", "approval", str(event_id))]


def test_routes_list_each_consumer_under_its_event_types() -> None:
    collections = ["collections"]  # 4.1: wakes the collection cases
    assert routes() == {
        "ar.payment.applied": ["collections", "erp-writer", "signaller"],
        "ar.dispute.decided": ["collections", "signaller"],
        "ar.outbound_message.decided": ["collections", "signaller"],
        "ar.dispute.opened": collections,
        "ar.dispute.resolved": collections,
        "ar.dispute.saga_failed": collections,
        "sales_hold.opened": collections,
        "sales_hold.released": collections,
        "ar.email.facts_extracted": collections,
        "collection.case_closed": collections,
        "collection.step_skipped": collections,
        # 4.4: an MCP client asked for the due reminder (the case drafts, a person approves).
        "collection.reminder_requested": collections,
        # 4.3: an e-invoice rejected (the case pauses) or accepted (it resumes).
        "einvoice.rejected": collections,
        "einvoice.accepted": collections,
    }
    assert all(name == name.lower() for name in CONSUMERS)
