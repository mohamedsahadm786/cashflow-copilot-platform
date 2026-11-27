"""Dispute triage as a workflow (BLUEPRINT 9.4; phase 3.6, approved 26 Nov 2026).

    DisputeTriage   `{t}:dispute:{dispute id}`   started by EmailIngest for a dispute email
                                                 with valid facts

1. `open_dispute` (`io`): the row + outbox `ar.dispute.opened`, status `investigating`;
   idempotent per source email (the dispute id is derived from the email). An email that
   can't open one (not a dispute, invalid facts, customer unknown or ambiguous) ends the
   workflow: the email stays for a person.
2. `recommend_dispute` (`llm`, the worker-agents process): the bounded agent loop
   (`cashflow.disputes.agent`: ≤ 8 tool calls, ≤ 60 s), heartbeating after every turn and
   tool call; then the recommendation, status `recommended`, outbox `ar.dispute.recommended`
   and audit in one transaction. When every attempt fails (the provider stayed down),
   `escalate_dispute` (`io`) stores `escalate` / `agent_unavailable`: a person decides.
3. **3.7: wait for a person** (behind `workflow.patched("approval-3.7")`, so triages
   started before it replay on their old path and end here). The `approval` signal
   (from the outbox via the signaller, `ar.dispute.decided`) only means "look again":
   `dispute_state` re-reads the dispute. Still `recommended` / `awaiting_controller` → keep
   waiting (`remind_decision` after 3 days, then daily). Approved with a requested credit
   note → the `CreditNoteSaga` child, awaited; when the ERP refused the credit note before
   creating it, the dispute is `recommended` again and the wait starts over. Anything else
   (`closed_no_action`, `awaiting_evidence`, `needs_manual_action`) → done.
   Also 3.7: `embed_dispute` (`llm`, best effort) right after a dispute is opened, so it is
   searchable as a similar case from the start.

**Why the agent is one activity, not a workflow per tool call**: the loop's state is the
transcript, which holds tool results (contract text, invoice fields); putting it in
Temporal's history would copy tenant data into it at every step and make every replay
re-read it. One activity with a 60 s budget is short enough to retry whole; its evidence
rows are tagged with the run, so a retried run cites only its own.

Workflow code here is deterministic: no I/O, no clock, no random. Ids only in payloads.
"""

from __future__ import annotations

from temporalio import workflow
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.credit_notes import CreditNoteSaga, credit_note_workflow_id
    from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
    from cashflow.workflows.types import (
        DecisionChanged,
        DecisionReminder,
        DisputeOpened,
        DisputeRecommended,
        DisputeRef,
        DisputeState,
        SagaResult,
        TriageRef,
    )


def dispute_workflow_id(tenant_id: str, dispute_id: str) -> str:
    return f"{tenant_id}:dispute:{dispute_id}"


@workflow.defn(name="DisputeTriage")
class DisputeTriage:
    def __init__(self) -> None:
        self._seen: set[str] = set()  # signal ids already handled
        self._changed = False
        self._status = "starting"

    @workflow.signal(name="approval")
    def approval(self, signal: DecisionChanged) -> None:
        if signal.event_id not in self._seen:
            self._seen.add(signal.event_id)
            self._changed = True

    @workflow.query(name="status")
    def status(self) -> str:
        return self._status

    @workflow.run
    async def run(self, ref: TriageRef) -> DisputeRecommended | None:
        opened: DisputeOpened = await workflow.execute_activity_method(
            DisputeActivities.open_dispute,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )
        if opened.outcome == "not_opened":
            workflow.logger.info("no dispute opened", extra={"reason": opened.reason})
            return None
        dispute = DisputeRef(ref.tenant_id, opened.dispute_id)
        approvals = workflow.patched("approval-3.7")
        if approvals and opened.outcome == "opened":
            await self._embed(dispute)
        self._status = "recommending"
        recommended = await self._recommend(dispute)
        if approvals:
            await self._decide(dispute)
        return recommended

    @staticmethod
    async def _recommend(dispute: DisputeRef) -> DisputeRecommended:
        try:
            return await workflow.execute_activity_method(
                DisputeAiActivities.recommend_dispute,
                dispute,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.DISPUTE_RECOMMEND_TIMEOUT,
                heartbeat_timeout=p.DISPUTE_HEARTBEAT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("dispute agent failed; a person decides")
            return await workflow.execute_activity_method(
                DisputeActivities.escalate_dispute,
                dispute,
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )

    async def _decide(self, dispute: DisputeRef) -> None:
        reminders, wait = 0, p.FIRST_REMINDER
        while True:
            state = await self._state(dispute)
            self._status = state.status
            if not state.waiting:
                if state.status != "approved" or state.credit_note_id is None:
                    return  # closed, waiting for evidence, a manual task, or resolved
                self._status = "credit_note_saga"
                saga: SagaResult = await workflow.execute_child_workflow(
                    CreditNoteSaga.run,
                    dispute,
                    id=credit_note_workflow_id(dispute.tenant_id, dispute.dispute_id),
                    task_queue=p.WF_QUEUE,
                )
                self._status = saga.outcome
                if saga.outcome != "back_to_recommended":
                    return
                reminders, wait = 0, p.FIRST_REMINDER  # a new round of decisions
                continue
            try:
                await workflow.wait_condition(lambda: self._changed, timeout=wait)
            except TimeoutError:
                reminders += 1
                await workflow.execute_activity_method(
                    DisputeActivities.remind_decision,
                    DecisionReminder(dispute.tenant_id, "dispute", dispute.dispute_id, reminders),
                    task_queue=p.IO_QUEUE,
                    start_to_close_timeout=p.IO_TIMEOUT,
                    retry_policy=p.IO_RETRY,
                )
                wait = p.NEXT_REMINDER
                continue
            self._changed = False

    @staticmethod
    async def _state(dispute: DisputeRef) -> DisputeState:
        return await workflow.execute_activity_method(
            DisputeActivities.dispute_state,
            dispute,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )

    @staticmethod
    async def _embed(dispute: DisputeRef) -> None:
        try:
            await workflow.execute_activity_method(
                DisputeAiActivities.embed_dispute,
                dispute,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.LLM_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            # Nothing waits on it: the dispute is still triaged, just not searchable yet.
            workflow.logger.warning("dispute embedding failed; not searchable yet")
