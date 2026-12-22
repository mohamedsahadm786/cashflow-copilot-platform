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

**ErpSync, then the held emails (P2-18).** After the sync (and the rematch), one io activity
`recheck_held_senders` releases the emails the sender gate held whose sender is now an ERP
contact (`cashflow.mail.sender.release_known_senders`), and the sync starts one
`EmailIngest` per email again, abandoned, with its own id (`email_recheck_workflow_id`;
`ALLOW_DUPLICATE_FAILED_ONLY`, so a second sync can't start it twice). It runs after
**every** sync, not only one that reported new contacts: a sync activity retried after a
crash reports only its own attempt's writes, so "contacts added" could be lost, while "held
and the sender is now known" is read from the rows each time (one small query).
"""

from __future__ import annotations

import contextlib

from temporalio import workflow
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.activities import BankActivities, ErpActivities, PollActivities
    from cashflow.workflows.bank import BankStatementIngest, statement_workflow_id
    from cashflow.workflows.mail import EmailIngest, email_recheck_workflow_id
    from cashflow.workflows.mail_activities import MailActivities
    from cashflow.workflows.types import (
        EmailRef,
        ErpSyncRef,
        ErpSyncSummary,
        PollRef,
        StatementRef,
        StoredFile,
        TenantRef,
    )

# P2-18: runs started before it end after the rematch when replayed.
RECHECK_PATCH = "recheck-held-senders-p2-18"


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
        if workflow.patched(RECHECK_PATCH):
            for email in await workflow.execute_activity_method(
                MailActivities.recheck_held_senders,
                TenantRef(ref.tenant_id),
                task_queue=p.IO_QUEUE,
                start_to_close_timeout=p.IO_TIMEOUT,
                retry_policy=p.IO_RETRY,
            ):
                await self._recheck(email)
        return summary

    @staticmethod
    async def _recheck(email: EmailRef) -> None:
        # Already running or done: an earlier sync started it (or a replay after a crash).
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await workflow.start_child_workflow(
                EmailIngest.run,
                email,
                id=email_recheck_workflow_id(
                    email.tenant_id, email.connection_id, email.message_id
                ),
                task_queue=p.WF_QUEUE,
                parent_close_policy=ParentClosePolicy.ABANDON,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
            )
