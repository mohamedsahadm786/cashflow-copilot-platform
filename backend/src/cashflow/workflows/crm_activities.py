"""The CRM's `io` activities (phase 4.0): the sync, the daily check, the hold rule.

Each is safe to run twice (see `workflows/crm.py`). The tenant comes from the workflow input;
every query runs inside `tenant_transaction` (RLS), as in the API.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity

from cashflow.crm.holds import evaluate_sales_holds, uae_today
from cashflow.security.envelope import Kms
from cashflow.sync.connections import open_crm_connector
from cashflow.sync.crm import reconcile_open_opportunities, run_crm_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.types import CrmSyncRef, CrmSyncSummary, HoldSummary, TenantRef


class CrmActivities:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        kms: Kms,
        *,
        allow_fake: bool,
        today: Callable[[], dt.date] = uae_today,
    ) -> None:
        self._sessions, self._kms, self._allow_fake, self._today = (
            sessionmaker,
            kms,
            allow_fake,
            today,
        )

    async def _open(self, ref: CrmSyncRef) -> Any:
        async with tenant_transaction(self._sessions, uuid.UUID(ref.tenant_id)) as s:
            return await open_crm_connector(
                s,
                self._kms,
                uuid.UUID(ref.connection_id),
                allow_fake=self._allow_fake,
                today=self._today(),
            )

    @activity.defn(name="crm_sync")
    async def crm_sync(self, ref: CrmSyncRef) -> CrmSyncSummary:
        """One incremental sync. A wrong secret or a missing field is permanent (the
        connection goes to `error`); a spent API budget ends the run early, not as an error."""
        connector = await self._open(ref)
        try:
            report = await run_crm_sync(
                self._sessions,
                uuid.UUID(ref.tenant_id),
                uuid.UUID(ref.connection_id),
                connector,
                on_batch=activity.heartbeat,
            )
        finally:
            await connector.aclose()
        return CrmSyncSummary(
            report.accounts_linked,
            report.accounts_unlinked,
            report.contacts_written,
            report.opportunities_written,
            report.throttled,
        )

    @activity.defn(name="crm_reconcile")
    async def crm_reconcile(self, ref: CrmSyncRef) -> int:
        connector = await self._open(ref)
        try:
            return await reconcile_open_opportunities(
                self._sessions, uuid.UUID(ref.tenant_id), uuid.UUID(ref.connection_id), connector
            )
        finally:
            await connector.aclose()

    @activity.defn(name="crm_evaluate_holds")
    async def crm_evaluate_holds(self, ref: TenantRef) -> HoldSummary:
        report = await evaluate_sales_holds(
            self._sessions, uuid.UUID(ref.tenant_id), today=self._today()
        )
        return HoldSummary(
            report.opened,
            report.released,
            report.kept,
            report.currency_tasks_opened + report.currency_tasks_closed,
        )

    def all(self) -> list[Callable[..., Any]]:
        return [self.crm_sync, self.crm_reconcile, self.crm_evaluate_holds]
