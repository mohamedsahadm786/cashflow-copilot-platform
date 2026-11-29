"""Sync a tenant's mailboxes now (operator tool, phase 3.1a).

    make mail-sync TENANT=rimalcrest     (= uv run python -m cashflow.workflows.mail_sync ...)

Needs Temporal and the workers (`make up`, `make worker`). For each mailbox connection of
the tenant that isn't disabled, it sends `changed` to the mailbox's `MailboxSync`
(signal-with-start, the same call the Gmail webhook makes), waits for that run and prints
what it did. Safe to run again: what was fetched before is not fetched twice.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.client import Client

from cashflow.config import load_settings
from cashflow.db.enums import ConnectionStatus
from cashflow.db.models.integrations import Connection
from cashflow.observability import tracing
from cashflow.sync.connections import MAIL_KINDS, receives_mail_sql
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.mail import MailboxSync, mailsync_workflow_id
from cashflow.workflows.policies import WF_QUEUE
from cashflow.workflows.types import MailSyncRef

WAIT_S = 600.0


async def sync_tenant(slug: str) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}")
            return 2
        async with tenant_transaction(sessions, tenant.tenant_id) as s:
            rows = (
                await s.execute(
                    select(Connection.id, Connection.display_name).where(
                        Connection.kind.in_(MAIL_KINDS),
                        Connection.status != ConnectionStatus.DISABLED,
                        receives_mail_sql(),  # 3.10: a send-only mailbox is never synced
                    )
                )
            ).all()
        if not rows:
            print(f"tenant {slug!r} has no mailbox connection")
            return 2
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        for connection_id, name in rows:
            t, c = str(tenant.tenant_id), str(connection_id)
            handle = await client.start_workflow(
                MailboxSync.run,
                MailSyncRef(t, c),
                id=mailsync_workflow_id(t, c),
                task_queue=WF_QUEUE,
                start_signal="changed",
                start_signal_args=["manual"],
            )
            summary = await asyncio.wait_for(handle.result(), WAIT_S)
            print(
                f"{name}: {summary.pages} page(s), {summary.children_started} message(s)"
                f" handed to EmailIngest, cursor {summary.cursor}"
            )
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync a tenant's mailboxes now")
    parser.add_argument("--tenant", required=True, help="the tenant's slug, e.g. rimalcrest")
    return asyncio.run(sync_tenant(parser.parse_args().tenant))


if __name__ == "__main__":
    sys.exit(main())
