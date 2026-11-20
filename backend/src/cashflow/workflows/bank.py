"""The bank flow as workflows (BLUEPRINT 9.4; approved 19 Nov 2026).

    BankStatementIngest  `{t}:bank:{sha256}`       rules over the file, then a child per open line
    CashApplication      `{t}:bankline:{line id}`  waits (days if needed) until the line is done

**BankStatementIngest** (started by the upload API; from 2.3b also by the SFTP poll):
1. `match_statement` (io): the rules R1-R6 over the file's new credit lines, all in one
   activity: they take milliseconds, so a workflow per line would only add cost.
2. One `CashApplication` child per line still open (review / unmatched), started in batches
   of 20. Children are **abandoned** on purpose: the file's work is done when they exist, and
   each line then lives on its own for as long as it waits for a person.

**CashApplication** never moves money. Who applies a payment is decided in the API (option A,
19 Nov 2026): a person's approval and the money move in **one** database transaction, so the
books are right the moment they click. The workflow:
1. reads the line; a line still `new` (its invoice changed under the rules) gets `match_line`;
2. waits for the `line_changed` signal (an approval, a rejection, a manual match), costing
   nothing while it waits. Each signal only means "look again": it re-reads the line, so a
   late, repeated or lost-then-resent signal can't put it in a wrong state;
3. after 3 days without a decision, `remind_review`, then one reminder a day;
4. ends when the line is applied, auto-applied or ignored.

Workflow code here is deterministic: no I/O, no `datetime.now()`, no random. Temporal replays
it from its history after a worker crash, and the replay must take the same path.
"""

from __future__ import annotations

import asyncio
import contextlib

from temporalio import workflow
from temporalio.exceptions import ActivityError, WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.activities import AiActivities, BankActivities
    from cashflow.workflows.types import (
        LineChanged,
        LineRef,
        LineState,
        MatchSummary,
        Reminder,
        StatementRef,
    )


def statement_workflow_id(tenant_id: str, sha256: str) -> str:
    return f"{tenant_id}:bank:{sha256}"


def line_workflow_id(tenant_id: str, bank_line_id: str) -> str:
    return f"{tenant_id}:bankline:{bank_line_id}"


@workflow.defn(name="CashApplication")
class CashApplication:
    def __init__(self) -> None:
        self._seen: set[str] = set()  # signal ids already handled (BLUEPRINT 9.4)
        self._changed = False
        self._status = "starting"

    @workflow.signal(name="line_changed")
    def line_changed(self, signal: LineChanged) -> None:
        if signal.event_id not in self._seen:
            self._seen.add(signal.event_id)
            self._changed = True

    @workflow.query(name="status")
    def status(self) -> str:
        return self._status

    @workflow.run
    async def run(self, line: LineRef, reminders_sent: int = 0) -> str:
        state = await self._line_state(line)
        if state.status == "new":
            state = await workflow.execute_activity_method(
                BankActivities.match_line,
                line,
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
        # 2.4a: a line the rules couldn't decide gets the AI step once. `patched` keeps
        # workflows started before this change on their old path (BLUEPRINT 9.4).
        if state.status == "unmatched" and workflow.patched("ai-suggest-2.4a"):
            state = await self._ai(line, state)
        reminders = reminders_sent
        wait = p.FIRST_REMINDER if reminders == 0 else p.NEXT_REMINDER
        while not state.final:
            self._status = state.status
            if workflow.info().is_continue_as_new_suggested():  # a very long wait: fresh history
                workflow.continue_as_new(args=[line, reminders])
            try:
                await workflow.wait_condition(lambda: self._changed, timeout=wait)
            except TimeoutError:
                reminders += 1
                await workflow.execute_activity_method(
                    BankActivities.remind_review,
                    Reminder(line, reminders),
                    task_queue=p.IO_QUEUE,
                    start_to_close_timeout=p.IO_TIMEOUT,
                    retry_policy=p.IO_RETRY,
                )
                wait = p.NEXT_REMINDER
                continue
            self._changed = False
            state = await self._line_state(line)
        self._status = state.status
        return state.status

    @staticmethod
    async def _ai(line: LineRef, state: LineState) -> LineState:
        """Optional help: if the AI step fails for good, the line just waits for a person."""
        try:
            return await workflow.execute_activity_method(
                AiActivities.ai_suggest,
                line,
                task_queue=p.LLM_QUEUE,
                start_to_close_timeout=p.AI_SUGGEST_TIMEOUT,
                retry_policy=p.LLM_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("AI step failed; the line waits for a person")
            return state

    @staticmethod
    async def _line_state(line: LineRef) -> LineState:
        return await workflow.execute_activity_method(
            BankActivities.line_state,
            line,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )


@workflow.defn(name="BankStatementIngest")
class BankStatementIngest:
    @workflow.run
    async def run(self, ref: StatementRef) -> MatchSummary:
        summary = await workflow.execute_activity_method(
            BankActivities.match_statement,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )
        ids = summary.follow_up
        for i in range(0, len(ids), p.CHILD_BATCH):
            await asyncio.gather(
                *(self._start(ref.tenant_id, x) for x in ids[i : i + p.CHILD_BATCH])
            )
        return summary

    @staticmethod
    async def _start(tenant_id: str, bank_line_id: str) -> None:
        # Already started: a replay after a crash, or the line is already being followed.
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await workflow.start_child_workflow(
                CashApplication.run,
                LineRef(tenant_id, bank_line_id),
                id=line_workflow_id(tenant_id, bank_line_id),
                task_queue=p.WF_QUEUE,
                parent_close_policy=ParentClosePolicy.ABANDON,
            )
