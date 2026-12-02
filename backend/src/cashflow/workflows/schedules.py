"""The per-tenant schedules (BLUEPRINT 9.3; values agreed 19 Nov 2026).

    make schedules        (= uv run python -m cashflow.workflows.schedules)

| Schedule id                | Every  | Starts                                          |
|----------------------------|--------|-------------------------------------------------|
| `{t}:sched:bank-poll`      | 10 min | `BankStatementPoll` (the tenant's drop)         |
| `{t}:sched:erp-sync:{c}`   | 15 min | `ErpSync` for each ERP connection `c`           |
| `{t}:sched:mail-sync:{c}`  | 15 min | `MailboxSync` per mailbox `c` (catch-up, 3.1a)  |
| `{t}:sched:mail-renew:{c}` | 24 h   | `MailSubscriptionRenew` per mailbox `c` (3.1a)  |
| `{t}:sched:crm-sync:{c}`   | 15 min | `CrmSync` per Salesforce connection `c` (4.0)   |
| `{t}:sched:crm-daily:{c}`  | 24 h   | `SalesHoldReview` per Salesforce connection (4.0) |
| `{t}:sched:collections-scan` | 24 h | `CollectionsScan` (4.1), tenants with an invoice |

No Salesforce connection (or only a disabled one) → no CRM schedule at all: the CRM is
optional (ADR-021), and the core runs exactly as before without it.

The mail sync is the catch-up behind the push (a lost or late Gmail push is picked up within
15 minutes); the renewal keeps the Gmail watch alive (it lasts 7 days).

Every schedule: **overlap = skip** (a run still going → no second one), **catch-up window =
10 min** (Temporal's default is 1 year: after a day-long outage it would make up every missed
tick; we want at most one), **jitter up to 60 s** (1,000 tenants' polls must not all hit the
bank and the ERP at :00:00).

`ensure_schedules` creates what is missing, **updates** what exists and **deletes** what is no
longer wanted, so running it again (after a deploy that changes a value, when a tenant is added
or offboarded) is safe. In production it
runs when a tenant is activated and on deploy; on the laptop, `make schedules`.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleUpdate,
    ScheduleUpdateInput,
)

from cashflow.config import load_settings
from cashflow.db.enums import ConnectionKind, ConnectionStatus
from cashflow.db.models.customers import Invoice
from cashflow.db.models.integrations import Connection
from cashflow.observability import tracing
from cashflow.sync.connections import receives_mail
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows import policies as p
from cashflow.workflows.collections import CollectionsScan
from cashflow.workflows.crm import CrmSync, SalesHoldReview
from cashflow.workflows.intake import BankStatementPoll, ErpSync
from cashflow.workflows.mail import MailboxSync, MailSubscriptionRenew
from cashflow.workflows.types import (
    CrmSyncRef,
    ErpSyncRef,
    MailRenewRef,
    MailSyncRef,
    PollRef,
    TenantRef,
)

# Only the per-tenant schedules made here: `{tenant uuid}:sched:...` (never `platform:...`).
TENANT_SCHEDULE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:sched:"
)


def _timing(every: timedelta) -> tuple[ScheduleSpec, SchedulePolicy]:
    return (
        ScheduleSpec(intervals=[ScheduleIntervalSpec(every=every)], jitter=p.JITTER),
        SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP, catchup_window=p.CATCHUP_WINDOW),
    )


def bank_poll_schedule(tenant_id: uuid.UUID, slug: str) -> tuple[str, Schedule]:
    spec, policy = _timing(p.BANK_POLL_EVERY)
    action = ScheduleActionStartWorkflow(
        BankStatementPoll.run,
        PollRef(str(tenant_id), slug),
        id=f"{tenant_id}:bank-poll",  # Temporal adds the start time to each run's id
        task_queue=p.WF_QUEUE,
    )
    return f"{tenant_id}:sched:bank-poll", Schedule(action=action, spec=spec, policy=policy)


def erp_sync_schedule(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> tuple[str, Schedule]:
    spec, policy = _timing(p.ERP_SYNC_EVERY)
    action = ScheduleActionStartWorkflow(
        ErpSync.run,
        ErpSyncRef(str(tenant_id), str(connection_id)),
        id=f"{tenant_id}:erp-sync:{connection_id}",
        task_queue=p.WF_QUEUE,
    )
    return (
        f"{tenant_id}:sched:erp-sync:{connection_id}",
        Schedule(action=action, spec=spec, policy=policy),
    )


def mail_sync_schedule(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> tuple[str, Schedule]:
    spec, policy = _timing(p.MAIL_SYNC_EVERY)
    action = ScheduleActionStartWorkflow(
        MailboxSync.run,
        MailSyncRef(str(tenant_id), str(connection_id)),
        id=f"{tenant_id}:mailsync:{connection_id}",  # + the start time, from Temporal
        task_queue=p.WF_QUEUE,
    )
    return (
        f"{tenant_id}:sched:mail-sync:{connection_id}",
        Schedule(action=action, spec=spec, policy=policy),
    )


def mail_renew_schedule(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> tuple[str, Schedule]:
    spec, policy = _timing(p.MAIL_RENEW_EVERY)
    action = ScheduleActionStartWorkflow(
        MailSubscriptionRenew.run,
        MailRenewRef(str(tenant_id), str(connection_id)),
        id=f"{tenant_id}:mail-renew:{connection_id}",
        task_queue=p.WF_QUEUE,
    )
    return (
        f"{tenant_id}:sched:mail-renew:{connection_id}",
        Schedule(action=action, spec=spec, policy=policy),
    )


def crm_sync_schedule(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> tuple[str, Schedule]:
    spec, policy = _timing(p.CRM_SYNC_EVERY)
    action = ScheduleActionStartWorkflow(
        CrmSync.run,
        CrmSyncRef(str(tenant_id), str(connection_id)),
        id=f"{tenant_id}:crm-sync:{connection_id}",
        task_queue=p.WF_QUEUE,
    )
    return (
        f"{tenant_id}:sched:crm-sync:{connection_id}",
        Schedule(action=action, spec=spec, policy=policy),
    )


def crm_daily_schedule(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> tuple[str, Schedule]:
    spec, policy = _timing(p.CRM_DAILY_EVERY)
    action = ScheduleActionStartWorkflow(
        SalesHoldReview.run,
        CrmSyncRef(str(tenant_id), str(connection_id)),
        id=f"{tenant_id}:crm-daily:{connection_id}",
        task_queue=p.WF_QUEUE,
    )
    return (
        f"{tenant_id}:sched:crm-daily:{connection_id}",
        Schedule(action=action, spec=spec, policy=policy),
    )


def collections_scan_schedule(tenant_id: uuid.UUID) -> tuple[str, Schedule]:
    """4.1: the daily scan that opens a collection case per overdue invoice."""
    spec, policy = _timing(p.COLLECTIONS_SCAN_EVERY)
    action = ScheduleActionStartWorkflow(
        CollectionsScan.run,
        TenantRef(str(tenant_id)),
        id=f"{tenant_id}:collections-scan",
        task_queue=p.WF_QUEUE,
    )
    return (
        f"{tenant_id}:sched:collections-scan",
        Schedule(action=action, spec=spec, policy=policy),
    )


async def upsert_schedule(client: Client, schedule_id: str, schedule: Schedule) -> str:
    """Create it, or replace the existing one's definition. Returns "created" or "updated"."""
    try:
        await client.create_schedule(schedule_id, schedule)
        return "created"
    except ScheduleAlreadyRunningError:

        def replace(_: ScheduleUpdateInput) -> ScheduleUpdate:
            return ScheduleUpdate(schedule=schedule)

        await client.get_schedule_handle(schedule_id).update(replace)
        return "updated"


async def wanted_schedules(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> list[tuple[str, Schedule]]:
    """Every active tenant's bank poll, an ERP sync per ERP connection, a mail sync and a
    watch renewal per mailbox (GMAIL / M365) connection, and a CRM sync and a daily hold
    review per Salesforce connection (4.0); disabled connections get none."""
    out = []
    for tenant in await list_active_tenants(sessionmaker):
        out.append(bank_poll_schedule(tenant.tenant_id, tenant.slug))
        async with tenant_transaction(sessionmaker, tenant.tenant_id) as s:
            rows = (
                await s.execute(
                    select(Connection.id, Connection.kind, Connection.config)
                    .where(Connection.status != ConnectionStatus.DISABLED)
                    .order_by(Connection.created_at, Connection.id)
                )
            ).all()
            has_invoices = await s.scalar(select(Invoice.id).limit(1)) is not None
        if has_invoices:  # 4.1: nothing to collect without an invoice
            out.append(collections_scan_schedule(tenant.tenant_id))
        for c, kind, config in rows:
            if kind is ConnectionKind.ODOO:
                out.append(erp_sync_schedule(tenant.tenant_id, c))
            elif kind is ConnectionKind.SALESFORCE:
                out.append(crm_sync_schedule(tenant.tenant_id, c))
                out.append(crm_daily_schedule(tenant.tenant_id, c))
            elif kind in (ConnectionKind.GMAIL, ConnectionKind.M365) and receives_mail(config):
                # A send-only mailbox (3.10, `"inbound": false`) is never synced.
                out.append(mail_sync_schedule(tenant.tenant_id, c))
                out.append(mail_renew_schedule(tenant.tenant_id, c))
    return out


async def ensure_schedules(
    client: Client, sessionmaker: async_sessionmaker[AsyncSession]
) -> dict[str, str]:
    """Create or update every wanted schedule, and **delete** our schedules that are no longer
    wanted (an offboarded tenant, a removed ERP connection, a demo tenant recreated with a new
    id): otherwise they would keep starting workflows for something that no longer exists."""
    wanted = dict(await wanted_schedules(sessionmaker))
    done = {sid: await upsert_schedule(client, sid, sched) for sid, sched in wanted.items()}
    async for listed in await client.list_schedules():
        if TENANT_SCHEDULE.match(listed.id) and listed.id not in wanted:
            await client.get_schedule_handle(listed.id).delete()
            done[listed.id] = "deleted"
    return done


async def prune_schedules(
    client: Client, sessionmaker: async_sessionmaker[AsyncSession]
) -> list[str]:
    """Only the deleting half of `ensure_schedules` (3.10, `make demo-live`): our schedules
    that no longer match anything (a connection the demo re-seed deleted, a mailbox made
    send-only, a tenant recreated with a new id). Creates and changes nothing."""
    wanted = {sid for sid, _ in await wanted_schedules(sessionmaker)}
    gone = []
    async for listed in await client.list_schedules():
        if TENANT_SCHEDULE.match(listed.id) and listed.id not in wanted:
            await client.get_schedule_handle(listed.id).delete()
            gone.append(listed.id)
    return gone


async def main() -> None:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        done = await ensure_schedules(client, async_sessionmaker(engine, expire_on_commit=False))
        for schedule_id, what in done.items():
            print(f"{what:8} {schedule_id}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
