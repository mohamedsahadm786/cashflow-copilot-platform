"""Work that starts on a timer: new bank files and ERP changes (BLUEPRINT 9.3, 9.4; 2.3c).

    BankStatementPoll  started every 10 min per tenant   list the drop → load each file →
                                                         a BankStatementIngest per new file
    ErpSync            started every 15 min per ERP      one incremental sync (1.6b)

Both are started by Temporal **schedules** (`schedules.py`), never by a person: drop a file in
the bank folder and it is loaded and matched with no click.

**BankStatementPoll** loads files one at a time (`store_bank_file` reads the bytes inside the
activity: they never enter the history) and starts a `BankStatementIngest` child for each
new one, abandoned like the per-line children: the poll is done when the files are loaded.
A file loaded before (`duplicate`) or unreadable (`rejected`, moved aside) starts nothing.
"""

from __future__ import annotations

import contextlib

from temporalio import workflow
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.activities import BankActivities, ErpActivities, PollActivities
    from cashflow.workflows.bank import BankStatementIngest, statement_workflow_id
    from cashflow.workflows.types import (
        ErpSyncRef,
        ErpSyncSummary,
        PollRef,
        StatementRef,
        StoredFile,
        TenantRef,
    )


@workflow.defn(name="BankStatementPoll")
class BankStatementPoll:
    @workflow.run
    async def run(self, ref: PollRef) -> list[StoredFile]:
        files = await workflow.execute_activity_method(
            PollActivities.list_bank_files,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.CONNECTOR_TIMEOUT,
            retry_policy=p.CONNECTOR_RETRY,
        )
        stored: list[StoredFile] = []
        for f in files:
            result = await workflow.execute_activity_method(
                PollActivities.store_bank_file,
                f,
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.CONNECTOR_TIMEOUT,
                retry_policy=p.CONNECTOR_RETRY,
            )
            stored.append(result)
            if result.outcome == "loaded" and result.statement_id and result.sha256:
                # Already started: a replay after a crash. Nothing else to do.
                with contextlib.suppress(WorkflowAlreadyStartedError):
                    await workflow.start_child_workflow(
                        BankStatementIngest.run,
                        StatementRef(ref.tenant_id, result.statement_id),
                        id=statement_workflow_id(ref.tenant_id, result.sha256),
                        task_queue=p.WF_QUEUE,
                        parent_close_policy=ParentClosePolicy.ABANDON,
                    )
        return stored


@workflow.defn(name="ErpSync")
class ErpSync:
    @workflow.run
    async def run(self, ref: ErpSyncRef) -> ErpSyncSummary:
        summary = await workflow.execute_activity_method(
            ErpActivities.erp_sync,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.ERP_SYNC_TIMEOUT,
            heartbeat_timeout=p.ERP_HEARTBEAT,
            retry_policy=p.CONNECTOR_RETRY,
        )
        # 2.4a: new or changed invoices can decide payments that arrived before them.
        new_invoices = summary.invoices_created + summary.invoices_updated
        if new_invoices and workflow.patched("rematch-2.4a"):
            await workflow.execute_activity_method(
                BankActivities.rematch_unmatched,
                TenantRef(ref.tenant_id),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            )
        return summary
