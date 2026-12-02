"""Collections as workflows (phase 4.1; BLUEPRINT 9.4; approved 30 Nov 2026).

    CollectionsScan   daily per tenant `{t}:sched:collections-scan`   collection_scan →
                      one CollectionCase child per case not ended (abandoned)
    CollectionCase    `{t}:collection:{invoice id}`                   the case's loop

**The loop** (`CollectionCase.run`): `collection_evaluate` (the whole state machine, in the
database: `cashflow.collections.case.evaluate`) answers what to do, the workflow does it:
- `draft` → `collection_draft` (`llm` queue: the model, the checks, else the template);
- `await_decision` → wait for a person (signal `approval`) or a recheck after 3 days;
- `send` → `collection_send` (`io`: the pauses again, then the guarded send, last);
- `wait` → a **durable timer** until the next step's date (days; a pause without an end is
  looked at again every 7 days), cut short by any signal;
- `done` → the case is closed or stopped: the workflow ends.

**Signals** (each: "look again"; the rows say what happened; a repeated `event_id` is
ignored): `payment_applied`, `dispute_changed`, `sales_hold`, `promise_to_pay`, `approval`,
`case_changed` (a person stopped or skipped). They come from the outbox through the
`collections` consumer (`cashflow.collections.relay`), never straight from the API.

**History stays bounded** (a case can live 45+ days, longer while a dispute pauses it):
the run **continues as new** after `COLLECTION_TURNS` loop turns, or earlier when Temporal
suggests it. Nothing is carried over but the ids: the state is in the database.

Workflow code here is deterministic: no I/O, no clock, no random.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta

from temporalio import workflow
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ActivityError, WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.collections_activities import (
        CollectionActivities,
        CollectionAiActivities,
    )
    from cashflow.workflows.types import (
        CaseChanged,
        CollectionDecision,
        CollectionRef,
        CollectionStepDone,
        CollectionStepRef,
        ScanSummary,
        TenantRef,
    )


def collection_workflow_id(tenant_id: str, invoice_id: str) -> str:
    return f"{tenant_id}:collection:{invoice_id}"


@workflow.defn(name="CollectionCase")
class CollectionCase:
    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._changed = False
        self._status = "starting"

    def _wake(self, signal: CaseChanged) -> None:
        if signal.event_id not in self._seen:
            self._seen.add(signal.event_id)
            self._changed = True

    @workflow.signal(name="payment_applied")
    def payment_applied(self, signal: CaseChanged) -> None:
        self._wake(signal)

    @workflow.signal(name="dispute_changed")
    def dispute_changed(self, signal: CaseChanged) -> None:
        self._wake(signal)

    @workflow.signal(name="sales_hold")
    def sales_hold(self, signal: CaseChanged) -> None:
        self._wake(signal)

    @workflow.signal(name="promise_to_pay")
    def promise_to_pay(self, signal: CaseChanged) -> None:
        self._wake(signal)

    @workflow.signal(name="approval")
    def approval(self, signal: CaseChanged) -> None:
        self._wake(signal)

    @workflow.signal(name="case_changed")
    def case_changed(self, signal: CaseChanged) -> None:
        self._wake(signal)

    @workflow.query(name="status")
    def status(self) -> str:
        return self._status

    @workflow.run
    async def run(self, ref: CollectionRef) -> str:
        step_ref = CollectionStepRef(ref.tenant_id, ref.invoice_id)
        turns = 0
        while True:
            if turns >= p.COLLECTION_TURNS or workflow.info().is_continue_as_new_suggested():
                workflow.continue_as_new(CollectionRef(ref.tenant_id, ref.invoice_id, ref.runs + 1))
            turns += 1
            self._changed = False
            decision: CollectionDecision = await workflow.execute_activity_method(
                CollectionActivities.collection_evaluate,
                step_ref,
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
            self._status = (
                decision.kind if decision.reason is None else (f"{decision.kind}:{decision.reason}")
            )
            if decision.kind == "done":
                return decision.reason or "done"
            if decision.kind == "draft":
                drafted = await self._draft(step_ref, decision.step or 0)
                if drafted not in ("drafted", "unchanged"):
                    # Failed, or nothing could be drafted (no recipient, no bank account, a
                    # hold that came in between): look again tomorrow or on a signal, never
                    # in a tight loop.
                    await self._sleep(p.COLLECTION_RETRY_AFTER)
                continue
            if decision.kind == "send":
                sent = await self._send(step_ref, decision.message_id)
                if sent not in ("sent", "blocked", "failed", "withdrawn"):
                    # Not sendable from here (no mailbox that can send): a task is open; look
                    # again tomorrow or when a person acts.
                    await self._sleep(p.COLLECTION_RETRY_AFTER)
                continue
            days = decision.wait_days or 1
            await self._sleep(timedelta(days=days))

    async def _sleep(self, wait: timedelta) -> None:
        """A durable timer, cut short by any signal."""
        if self._changed:
            return
        with contextlib.suppress(TimeoutError):
            await workflow.wait_condition(lambda: self._changed, timeout=wait)

    async def _draft(self, ref: CollectionStepRef, step: int) -> str:
        try:
            done: CollectionStepDone = await workflow.execute_activity_method(
                CollectionAiActivities.collection_draft,
                CollectionStepRef(ref.tenant_id, ref.invoice_id, step),
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.LLM_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("collection draft failed; trying again later")
            return "error"
        return done.outcome

    async def _send(self, ref: CollectionStepRef, message_id: str | None) -> str:
        try:
            done: CollectionStepDone = await workflow.execute_activity_method(
                CollectionActivities.collection_send,
                CollectionStepRef(ref.tenant_id, ref.invoice_id, 0, message_id),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.CONNECTOR_TIMEOUT,
                retry_policy=p.CONNECTOR_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("collection send failed; trying again later")
            return "error"
        return done.outcome


@workflow.defn(name="CollectionsScan")
class CollectionsScan:
    @workflow.run
    async def run(self, ref: TenantRef) -> ScanSummary:
        invoice_ids: list[str] = await workflow.execute_activity_method(
            CollectionActivities.collection_scan,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )
        started = 0
        for invoice_id in invoice_ids:
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await workflow.start_child_workflow(
                    CollectionCase.run,
                    CollectionRef(ref.tenant_id, invoice_id),
                    id=collection_workflow_id(ref.tenant_id, invoice_id),
                    task_queue=p.WF_QUEUE,
                    parent_close_policy=ParentClosePolicy.ABANDON,
                    # A case row not ended whose workflow is gone (failed, terminated) is
                    # started again; a running one is left alone (already started).
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                )
                started += 1
        return ScanSummary(len(invoice_ids), started)
