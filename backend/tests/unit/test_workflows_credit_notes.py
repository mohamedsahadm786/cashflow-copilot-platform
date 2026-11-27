"""DisputeTriage's approval wait and the CreditNoteSaga (phase 3.7), on the time-skipping
server with fake activities: the step order (ERP → e-invoice → resolve → draft → wait →
send last); the triage waits for the `approval` signal and reminds; an ERP that refuses
sends the dispute back to a new decision; an ERP that stays down ends in a manual task
(never a reversal); the MLS `RE` path stops before resolving; the 48 h e-invoice wait
makes a task and keeps waiting; a discarded reply is never sent."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowHandle
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.workflows import policies as p
from cashflow.workflows.credit_notes import CreditNoteSaga, credit_note_workflow_id
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.types import (
    DecisionChanged,
    DecisionReminder,
    DisputeOpened,
    DisputeRecommended,
    DisputeRef,
    DisputeState,
    EInvoiceStatusSignal,
    EInvoiceUpdate,
    EmbeddedDispute,
    OutboundRef,
    SagaFailure,
    SagaResult,
    SagaStep,
    TriageRef,
)
from tests.unit.test_workflows_bank import TENANT

DISPUTE = "0193a000-0000-7000-8000-00000000d001"
REF = DisputeRef(TENANT, DISPUTE)
NOTE, MESSAGE = "cn-1", "om-1"


class World:
    """The dispute, its credit note and its reply, as the fake activities see them."""

    def __init__(self) -> None:
        self.log: list[str] = []
        self.dispute = "recommended"
        self.erp = "ok"  # ok | refuses | down
        self.einvoice = "not_connected"  # not_connected | submitted
        self.message = "draft"
        self.recipient = True

    # -------------------------------------------------------------- triage
    @activity.defn(name="open_dispute")
    async def open_dispute(self, ref: TriageRef) -> DisputeOpened:
        return DisputeOpened(ref.dispute_id, "unchanged")

    @activity.defn(name="recommend_dispute")
    async def recommend_dispute(self, ref: DisputeRef) -> DisputeRecommended:
        return DisputeRecommended(ref.dispute_id, "unchanged", "full_credit", False)

    @activity.defn(name="escalate_dispute")
    async def escalate_dispute(self, ref: DisputeRef) -> DisputeRecommended:  # pragma: no cover
        return DisputeRecommended(ref.dispute_id, "recommended", "escalate", True)

    @activity.defn(name="dispute_state")
    async def dispute_state(self, ref: DisputeRef) -> DisputeState:
        self.log.append(f"state:{self.dispute}")
        waiting = self.dispute in ("recommended", "awaiting_controller")
        note = NOTE if self.dispute == "approved" else None
        return DisputeState(self.dispute, waiting, note)

    @activity.defn(name="remind_decision")
    async def remind_decision(self, reminder: DecisionReminder) -> bool:
        self.log.append(f"remind:{reminder.subject_type}:{reminder.number}")
        return True

    @activity.defn(name="embed_dispute")
    async def embed_dispute(self, ref: DisputeRef) -> EmbeddedDispute:
        self.log.append("embed")
        return EmbeddedDispute(ref.dispute_id, "embedded")

    # -------------------------------------------------------------- saga
    @activity.defn(name="create_credit_note_in_erp")
    async def create_credit_note_in_erp(self, ref: DisputeRef) -> SagaStep:
        self.log.append("create")
        if self.erp == "down":
            raise ApplicationError("Odoo: timed out", type="TransientConnectorError")
        if self.erp == "refuses":
            return SagaStep("refused", NOTE, reason="credit is more than the invoice owes")
        return SagaStep("created", NOTE)

    @activity.defn(name="einvoice_mode")
    async def einvoice_mode(self, ref: DisputeRef) -> SagaStep:
        self.log.append(f"einvoice:{self.einvoice}")
        return SagaStep(self.einvoice, NOTE)

    @activity.defn(name="record_einvoice_status")
    async def record_einvoice_status(self, update: EInvoiceUpdate) -> SagaStep:
        self.log.append(f"mls:{update.code}")
        return SagaStep("accepted" if update.code in ("AB", "AP") else "rejected", NOTE)

    @activity.defn(name="einvoice_overdue")
    async def einvoice_overdue(self, ref: DisputeRef) -> SagaStep:
        self.log.append("einvoice_overdue")
        return SagaStep("overdue", NOTE)

    @activity.defn(name="resolve_dispute")
    async def resolve_dispute(self, ref: DisputeRef) -> SagaStep:
        self.log.append("resolve")
        self.dispute = "resolved"
        return SagaStep("resolved", NOTE)

    @activity.defn(name="draft_reply")
    async def draft_reply(self, ref: DisputeRef) -> SagaStep:
        self.log.append("draft")
        if not self.recipient:
            return SagaStep("no_recipient", NOTE)
        return SagaStep("drafted", NOTE, MESSAGE)

    @activity.defn(name="message_state")
    async def message_state(self, ref: OutboundRef) -> SagaStep:
        self.log.append(f"message:{self.message}")
        return SagaStep(self.message, message_id=ref.message_id)

    @activity.defn(name="send_email")
    async def send_email(self, ref: OutboundRef) -> SagaStep:
        self.log.append("send")
        return SagaStep("sent", message_id=ref.message_id)

    @activity.defn(name="saga_failed")
    async def saga_failed(self, failure: SagaFailure) -> SagaStep:
        self.log.append(f"failed:{failure.stage}")
        if failure.stage == "create_refused":
            self.dispute = "recommended"
            return SagaStep("back_to_recommended", NOTE)
        self.dispute = "needs_manual_action"
        return SagaStep("needs_manual_action", NOTE)

    def io(self) -> list[Callable[..., Any]]:
        return [
            self.open_dispute,
            self.escalate_dispute,
            self.dispute_state,
            self.remind_decision,
            self.create_credit_note_in_erp,
            self.einvoice_mode,
            self.record_einvoice_status,
            self.einvoice_overdue,
            self.resolve_dispute,
            self.draft_reply,
            self.message_state,
            self.send_email,
            self.saga_failed,
        ]


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


@asynccontextmanager
async def workers(env: WorkflowEnvironment, world: World) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.WF_QUEUE, workflows=[DisputeTriage, CreditNoteSaga])
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.IO_QUEUE, activities=world.io())
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.LLM_QUEUE,
                activities=[world.recommend_dispute, world.embed_dispute],
            )
        )
        yield


async def _until(handle: WorkflowHandle[Any, Any], status: str) -> None:
    """Wait (in real time: no time skipped) until the workflow reports `status`."""
    for _ in range(200):
        with contextlib.suppress(Exception):  # not started yet
            if await handle.query("status") == status:
                return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {status}")


async def _saga(env: WorkflowEnvironment, world: World) -> SagaResult:
    return await env.client.execute_workflow(
        CreditNoteSaga.run,
        REF,
        id=credit_note_workflow_id(TENANT, DISPUTE),
        task_queue=p.WF_QUEUE,
    )


async def test_the_steps_run_in_order_and_the_email_goes_last(env: WorkflowEnvironment) -> None:
    world = World()
    world.message = "approved"  # decided before the saga asks
    async with workers(env, world):
        result = await _saga(env, world)
    assert result == SagaResult("sent", NOTE, MESSAGE)
    assert world.log == [
        "create",
        "einvoice:not_connected",
        "resolve",
        "embed",
        "draft",
        "message:approved",
        "send",
    ]


async def test_the_saga_waits_for_the_reply_approval_and_reminds(env: WorkflowEnvironment) -> None:
    world = World()
    async with workers(env, world):
        handle = await env.client.start_workflow(
            CreditNoteSaga.run,
            REF,
            id=credit_note_workflow_id(TENANT, DISPUTE),
            task_queue=p.WF_QUEUE,
        )
        await _until(handle, "awaiting_reply_approval")
        await env.sleep(p.FIRST_REMINDER + timedelta(minutes=1))  # 3 days: one reminder
        assert "send" not in world.log  # nothing is sent from draft
        world.message = "approved"
        await handle.signal(CreditNoteSaga.approval, DecisionChanged("ev-1"))
        await handle.signal(CreditNoteSaga.approval, DecisionChanged("ev-1"))  # a repeat
        result = await handle.result()
    assert result.outcome == "sent"
    assert "remind:outbound_message:1" in world.log
    assert world.log[-1] == "send" and world.log.count("send") == 1


async def test_a_discarded_reply_is_never_sent(env: WorkflowEnvironment) -> None:
    world = World()
    world.message = "discarded"
    async with workers(env, world):
        result = await _saga(env, world)
    assert result.outcome == "reply_discarded" and "send" not in world.log


async def test_no_allowlisted_contact_means_no_draft_and_no_send(env: WorkflowEnvironment) -> None:
    world = World()
    world.recipient = False
    async with workers(env, world):
        result = await _saga(env, world)
    assert result.outcome == "no_recipient"
    assert "resolve" in world.log and "send" not in world.log


async def test_an_erp_that_stays_down_is_a_manual_task_never_a_reversal(
    env: WorkflowEnvironment,
) -> None:
    world = World()
    world.erp = "down"
    async with workers(env, world):
        result = await _saga(env, world)
    assert result.outcome == "needs_manual_action"
    assert world.log.count("create") == p.CONNECTOR_RETRY.maximum_attempts  # every retry
    assert world.log[-1] == "failed:create_unknown"
    assert "resolve" not in world.log and "send" not in world.log


async def test_rejected_einvoice_stops_before_resolving(env: WorkflowEnvironment) -> None:
    world = World()
    world.einvoice = "submitted"
    async with workers(env, world):
        handle = await env.client.start_workflow(
            CreditNoteSaga.run,
            REF,
            id=credit_note_workflow_id(TENANT, DISPUTE),
            task_queue=p.WF_QUEUE,
        )
        await _until(handle, "awaiting_einvoice_status")
        await handle.signal(CreditNoteSaga.einvoice_status, EInvoiceStatusSignal("m1", "XX"))
        await handle.signal(CreditNoteSaga.einvoice_status, EInvoiceStatusSignal("m2", "RE", "BV"))
        result = await handle.result()
    assert result.outcome == "einvoice_rejected"
    assert world.log[-1] == "mls:RE"  # the unknown code was ignored
    assert "resolve" not in world.log and "draft" not in world.log


async def test_no_mls_status_in_48_hours_is_a_task_then_it_keeps_waiting(
    env: WorkflowEnvironment,
) -> None:
    world = World()
    world.einvoice, world.message = "submitted", "approved"
    async with workers(env, world):
        handle = await env.client.start_workflow(
            CreditNoteSaga.run,
            REF,
            id=credit_note_workflow_id(TENANT, DISPUTE),
            task_queue=p.WF_QUEUE,
        )
        await _until(handle, "awaiting_einvoice_status")
        await env.sleep(p.EINVOICE_WAIT + timedelta(hours=1))
        for _ in range(100):
            if "einvoice_overdue" in world.log:
                break
            await asyncio.sleep(0.05)
        await handle.signal(CreditNoteSaga.einvoice_status, EInvoiceStatusSignal("m1", "AB"))
        result = await handle.result()
    assert result.outcome == "sent"
    assert world.log.index("einvoice_overdue") < world.log.index("mls:AB")
    assert world.log.index("mls:AB") < world.log.index("resolve")


# ------------------------------------------------------------------ the triage's wait
async def _triage(env: WorkflowEnvironment) -> WorkflowHandle[Any, Any]:
    return await env.client.start_workflow(
        DisputeTriage.run,
        TriageRef(TENANT, "email-1", DISPUTE),
        id=dispute_workflow_id(TENANT, DISPUTE),
        task_queue=p.WF_QUEUE,
    )


async def test_the_triage_waits_for_a_decision_then_runs_the_saga(
    env: WorkflowEnvironment,
) -> None:
    world = World()
    world.message = "approved"
    async with workers(env, world):
        handle = await _triage(env)
        await _until(handle, "recommended")
        await env.sleep(p.FIRST_REMINDER + p.NEXT_REMINDER + timedelta(minutes=1))
        assert "create" not in world.log  # nothing happens without a person
        world.dispute = "approved"
        await handle.signal(DisputeTriage.approval, DecisionChanged("ev-9"))
        await handle.result()
    assert "remind:dispute:1" in world.log and "remind:dispute:2" in world.log
    assert world.log.index("state:approved") < world.log.index("create")
    assert world.log[-1] == "send"


async def test_an_erp_refusal_sends_the_dispute_back_for_a_new_decision(
    env: WorkflowEnvironment,
) -> None:
    world = World()
    world.dispute, world.erp = "approved", "refuses"
    async with workers(env, world):
        handle = await _triage(env)
        await _until(handle, "recommended")  # back to recommended after the saga
        assert world.log.count("failed:create_refused") == 1
        assert "resolve" not in world.log
        world.dispute = "closed_no_action"  # the person now rejects it
        await handle.signal(DisputeTriage.approval, DecisionChanged("ev-10"))
        await handle.result()
    assert world.log[-1] == "state:closed_no_action"
