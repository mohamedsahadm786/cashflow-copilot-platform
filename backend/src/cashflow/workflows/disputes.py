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
3. **Stop.** No approval, no credit note, no email: 3.7 adds the approval wait and the
   `CreditNoteSaga`.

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
    from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
    from cashflow.workflows.types import (
        DisputeOpened,
        DisputeRecommended,
        DisputeRef,
        TriageRef,
    )


def dispute_workflow_id(tenant_id: str, dispute_id: str) -> str:
    return f"{tenant_id}:dispute:{dispute_id}"


@workflow.defn(name="DisputeTriage")
class DisputeTriage:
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
