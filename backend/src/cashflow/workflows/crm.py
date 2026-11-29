"""The CRM's workflows (phase 4.0, ADR-021): the sync and the daily hold review.

    CrmSync          every 15 min per Salesforce connection   crm_sync → crm_evaluate_holds
    SalesHoldReview  every 24 h per Salesforce connection     crm_reconcile → crm_evaluate_holds

Both are started by schedules (`schedules.py`), only for tenants with a Salesforce connection
that isn't disabled: **no CRM, no schedule, no hold**; everything else runs as before.

The activities (queue `io`) are safe to run twice: the sync is idempotent and resumes from its
committed cursor (one heartbeat per committed batch, so a dead worker is noticed in 60 s and a
retry carries on); the hold rule opens at most one active hold per customer and deal under a
per-tenant lock; the reconciliation only marks deals that are already gone. "Today" for the
rule is the UAE date, read inside the activity (`uae_today`), never in workflow code and never
from the CRM.
"""

from __future__ import annotations

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from cashflow.workflows import policies as p
    from cashflow.workflows.crm_activities import CrmActivities
    from cashflow.workflows.types import CrmSyncRef, HoldSummary, TenantRef


@workflow.defn(name="CrmSync")
class CrmSync:
    @workflow.run
    async def run(self, ref: CrmSyncRef) -> HoldSummary:
        await workflow.execute_activity_method(
            CrmActivities.crm_sync,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.CRM_SYNC_TIMEOUT,
            heartbeat_timeout=p.CRM_HEARTBEAT,
            retry_policy=p.CONNECTOR_RETRY,
        )
        # Even a throttled run evaluates: the rule reads what is stored, and dates move.
        return await workflow.execute_activity_method(
            CrmActivities.crm_evaluate_holds,
            TenantRef(ref.tenant_id),
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )


@workflow.defn(name="SalesHoldReview")
class SalesHoldReview:
    @workflow.run
    async def run(self, ref: CrmSyncRef) -> HoldSummary:
        await workflow.execute_activity_method(
            CrmActivities.crm_reconcile,
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.CONNECTOR_TIMEOUT,
            retry_policy=p.CONNECTOR_RETRY,
        )
        return await workflow.execute_activity_method(
            CrmActivities.crm_evaluate_holds,
            TenantRef(ref.tenant_id),
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=p.IO_TIMEOUT,
            retry_policy=p.IO_RETRY,
        )
