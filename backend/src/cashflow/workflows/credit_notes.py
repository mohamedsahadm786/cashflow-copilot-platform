"""The credit-note saga as a workflow (BLUEPRINT 9.4; phase 3.7, approved 27 Nov 2026).

    CreditNoteSaga   `{t}:creditnote:{dispute id}`   a child of the dispute's DisputeTriage,
                                                     started after a person approved a credit

**The steps, in this order** (each an activity, each safe to run again):
1. `create_credit_note_in_erp` (connector timeout + retry): the ERP's credit note, `ref` =
   the dispute's number; looked up by it first, so a retry never creates a second one.
2. the e-invoice: `einvoice_mode`: no ASP connected → recorded as `not_connected`, go on.
   With an ASP (4.3): wait for the `einvoice_status` signal up to **48 h** (then
   `einvoice_overdue`: a task, and keep waiting); `record_einvoice_status`: `AB`/`AP` →
   accepted, go on; `RE` → a task "fix the credit note in the ERP", **stop: the dispute
   is not resolved**.
3. `resolve_dispute`: resolved, outcome, amount; outbox `ar.credit_note.issued` +
   `ar.dispute.resolved`. Then `embed_dispute` (`llm`, best effort: the resolved dispute
   becomes a "similar case" for the next ones).
4. `draft_reply`: the fixed-template reply, to an allowlisted contact, as a `draft`.
5. wait for a person's decision on it (signal `approval` = "look again"; `message_state`
   re-reads it; reminders after 3 days, then daily).
6. `send_email` **last**: the allowlist and the daily caps re-checked, then the mailbox.

**Failures** (`saga_failed`, BLUEPRINT 9.4 "As built in 3.7"): never a reversal. The ERP
refused step 1 → the dispute back to `recommended` (the triage waits for a new decision);
step 1 failed after every retry, or any later step failed for good → a task holding the
ERP reference, the dispute `needs_manual_action` if it wasn't resolved yet. A blocked or
unsendable reply is not a failure of the saga: the credit note stands; the message's own
status and task say what a person must do.

Workflow code here is deterministic: no I/O, no clock, no random. Ids only in payloads.
"""

from __future__ import annotations

from typing import Any

from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.credit_activities import CreditNoteActivities
    from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
    from cashflow.workflows.types import (
        DecisionChanged,
        DecisionReminder,
        DisputeRef,
        EInvoiceStatusSignal,
        EInvoiceUpdate,
        OutboundRef,
        SagaFailure,
        SagaResult,
        SagaStep,
    )

MLS_CODES = frozenset({"AB", "AP", "RE"})


def credit_note_workflow_id(tenant_id: str, dispute_id: str) -> str:
    return f"{tenant_id}:creditnote:{dispute_id}"


def _why(exc: ActivityError) -> str:
    cause = exc.cause
    return str(cause or exc)[:500]


async def _io(activity: Any, arg: Any, *, connector: bool = False) -> SagaStep:
    result: SagaStep = await workflow.execute_activity_method(
        activity,
        arg,
        task_queue=p.IO_QUEUE,
        start_to_close_timeout=p.CONNECTOR_TIMEOUT if connector else p.IO_TIMEOUT,
        retry_policy=p.CONNECTOR_RETRY if connector else p.IO_RETRY,
    )
    return result


@workflow.defn(name="CreditNoteSaga")
class CreditNoteSaga:
    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._changed = False
        self._mls: EInvoiceStatusSignal | None = None
        self._status = "starting"

    @workflow.signal(name="approval")
    def approval(self, signal: DecisionChanged) -> None:
        if signal.event_id not in self._seen:
            self._seen.add(signal.event_id)
            self._changed = True

    @workflow.signal(name="einvoice_status")
    def einvoice_status(self, signal: EInvoiceStatusSignal) -> None:
        """The first valid MLS status wins (it is the e-invoice's technical verdict); a
        repeat or an unknown code is ignored."""
        if signal.event_id in self._seen or signal.code not in MLS_CODES:
            return
        self._seen.add(signal.event_id)
        if self._mls is None:
            self._mls = signal

    @workflow.query(name="status")
    def status(self) -> str:
        return self._status

    @workflow.run
    async def run(self, ref: DisputeRef) -> SagaResult:
        self._status = "creating_credit_note"
        try:
            made = await _io(CreditNoteActivities.create_credit_note_in_erp, ref, connector=True)
        except ActivityError as exc:
            # Every retry failed: the ERP may or may not have created it. A person checks.
            return await self._failed(ref, "create_unknown", _why(exc))
        if made.outcome == "not_requested":
            self._status = "done"
            return SagaResult("not_requested")
        if made.outcome == "refused":
            return await self._failed(ref, "create_refused", made.reason or "refused")
        note = made.credit_note_id

        self._status = "einvoice"
        try:
            mls = await self._einvoice(ref)
        except ActivityError as exc:
            return await self._failed(ref, "einvoice", _why(exc), note)
        if mls == "rejected":
            self._status = "einvoice_rejected"
            return SagaResult("einvoice_rejected", note)

        self._status = "resolving"
        try:
            await _io(CreditNoteActivities.resolve_dispute, ref)
        except ActivityError as exc:
            return await self._failed(ref, "resolve", _why(exc), note)
        await self._embed(ref)

        self._status = "drafting_reply"
        try:
            drafted = await _io(CreditNoteActivities.draft_reply, ref)
        except ActivityError as exc:
            return await self._failed(ref, "draft", _why(exc), note)
        if drafted.outcome == "no_recipient" or drafted.message_id is None:
            self._status = "no_recipient"
            return SagaResult("no_recipient", note)
        message = OutboundRef(ref.tenant_id, drafted.message_id)

        decided = await self._await_reply_decision(message)
        if decided != "approved":
            self._status = "reply_discarded"
            return SagaResult("reply_discarded", note, message.message_id)

        self._status = "sending"
        try:
            sent = await _io(CreditNoteActivities.send_email, message, connector=True)
        except ActivityError as exc:
            await self._compensate(ref, "send", _why(exc), message.message_id)
            self._status = "send_failed"
            return SagaResult("send_failed", note, message.message_id)
        self._status = sent.outcome
        return SagaResult(
            "sent" if sent.outcome == "already_sent" else sent.outcome, note, message.message_id
        )

    async def _einvoice(self, ref: DisputeRef) -> str:
        mode = await _io(CreditNoteActivities.einvoice_mode, ref)
        if mode.outcome != "submitted":
            return mode.outcome  # not_connected | accepted | rejected
        self._status = "awaiting_einvoice_status"
        try:
            await workflow.wait_condition(lambda: self._mls is not None, timeout=p.EINVOICE_WAIT)
        except TimeoutError:
            await _io(CreditNoteActivities.einvoice_overdue, ref)
            await workflow.wait_condition(lambda: self._mls is not None)
        signal = self._mls
        if signal is None:  # pragma: no cover - the wait above only ends with one
            raise RuntimeError("no MLS status after the wait")
        done = await _io(
            CreditNoteActivities.record_einvoice_status,
            EInvoiceUpdate(ref.tenant_id, ref.dispute_id, signal.code, signal.reason),
        )
        return done.outcome

    async def _await_reply_decision(self, message: OutboundRef) -> str:
        """Until the draft is decided: each signal → re-read; reminders while it waits."""
        reminders, wait = 0, p.FIRST_REMINDER
        while True:
            state = await _io(CreditNoteActivities.message_state, message)
            if state.outcome != "draft":
                return state.outcome
            self._status = "awaiting_reply_approval"
            try:
                await workflow.wait_condition(lambda: self._changed, timeout=wait)
            except TimeoutError:
                reminders += 1
                await workflow.execute_activity_method(
                    DisputeActivities.remind_decision,
                    DecisionReminder(
                        message.tenant_id, "outbound_message", message.message_id, reminders
                    ),
                    task_queue=p.IO_QUEUE,
                    start_to_close_timeout=p.IO_TIMEOUT,
                    retry_policy=p.IO_RETRY,
                )
                wait = p.NEXT_REMINDER
                continue
            self._changed = False

    @staticmethod
    async def _embed(ref: DisputeRef) -> None:
        try:
            await workflow.execute_activity_method(
                DisputeAiActivities.embed_dispute,
                ref,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.LLM_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("dispute embedding failed; not searchable yet")

    async def _compensate(
        self, ref: DisputeRef, stage: str, why: str, message_id: str | None = None
    ) -> SagaStep:
        return await _io(
            CreditNoteActivities.saga_failed,
            SagaFailure(ref.tenant_id, ref.dispute_id, stage, why, message_id),
        )

    async def _failed(
        self, ref: DisputeRef, stage: str, why: str, note: str | None = None
    ) -> SagaResult:
        done = await self._compensate(ref, stage, why)
        self._status = done.outcome
        return SagaResult(done.outcome, note or done.credit_note_id)
