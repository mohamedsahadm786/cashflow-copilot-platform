"""The per-tenant schedules (BLUEPRINT 9.3; values agreed 19 Nov 2026).

    make schedules        (= uv run python -m cashflow.workflows.schedules)

| Schedule id              | Every  | Starts                                   |
|--------------------------|--------|------------------------------------------|
| `{t}:sched:bank-poll`    | 10 min | `BankStatementPoll` (the tenant's drop)  |
| `{t}:sched:erp-sync:{c}` | 15 min | `ErpSync` for each ERP connection `c`    |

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
from cashflow.db.models.integrations import Connection
from cashflow.observability import tracing
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows import policies as p
from cashflow.workflows.intake import BankStatementPoll, ErpSync
from cashflow.workflows.types import ErpSyncRef, PollRef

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
    """Every active tenant's bank poll, and an ERP sync per ERP connection not disabled."""
    out = []
    for tenant in await list_active_tenants(sessionmaker):
        out.append(bank_poll_schedule(tenant.tenant_id, tenant.slug))
        async with tenant_transaction(sessionmaker, tenant.tenant_id) as s:
            connection_ids = (
                await s.scalars(
                    select(Connection.id).where(
                        Connection.kind == ConnectionKind.ODOO,
                        Connection.status != ConnectionStatus.DISABLED,
                    )
                )
            ).all()
        out.extend(erp_sync_schedule(tenant.tenant_id, c) for c in connection_ids)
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
