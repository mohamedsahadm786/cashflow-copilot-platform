"""The `worker-workflows` process (BLUEPRINT 9.1): polls the `wf` and `io` task queues.

    make worker        (= uv run python -m cashflow.workflows.worker)

One process, two Temporal workers sharing one client and one database pool:
- `wf`: workflow code. It holds no connections and does no I/O; a workflow task is replayed
  from history, so this worker can die at any moment and another one carries on.
- `io`: the activities that touch Postgres, S3 and the outside systems (bank drop, ERP, and
  from 3.1a the mailbox). `max_concurrent_activities` caps how many run at once, so a big
  file can't open more database connections than the pool holds. The mailbox's fetch limit
  is a Redis token bucket, so this process holds a Redis client too.
The `llm` queue gets its own process (`worker-agents`) in 2.4, so slow model calls never hold
up database work and each fleet can be scaled on its own.

Stops cleanly on Ctrl+C / SIGTERM: Temporal hands any unfinished activity to the next worker.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from contextlib import AsyncExitStack, suppress

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.client import Client
from temporalio.worker import Worker

from cashflow.config import AppEnv, Settings, load_settings
from cashflow.connectors.mail.gmail import gmail_app_from_settings
from cashflow.events.erp_writer import connection_opener
from cashflow.observability import tracing
from cashflow.observability.health import (
    maybe_serve,
    postgres_check,
    temporal_check,
    workers_check,
)
from cashflow.observability.logs import configure_logging
from cashflow.ratelimit import RateLimiter
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import object_store_from_settings
from cashflow.workflows.activities import BankActivities, ErpActivities, PollActivities
from cashflow.workflows.bank import BankStatementIngest, CashApplication
from cashflow.workflows.collections import CollectionCase, CollectionsScan
from cashflow.workflows.collections_activities import CollectionActivities
from cashflow.workflows.credit_activities import CreditNoteActivities, mailbox_opener
from cashflow.workflows.credit_notes import CreditNoteSaga
from cashflow.workflows.crm import CrmSync, SalesHoldReview
from cashflow.workflows.crm_activities import CrmActivities
from cashflow.workflows.dispute_activities import DisputeActivities
from cashflow.workflows.disputes import DisputeTriage
from cashflow.workflows.document_activities import DocumentActivities
from cashflow.workflows.documents import DocumentIndex
from cashflow.workflows.intake import BankStatementPoll, ErpSync
from cashflow.workflows.mail import EmailIngest, MailboxSync, MailSubscriptionRenew
from cashflow.workflows.mail_activities import MailActivities
from cashflow.workflows.policies import IO_QUEUE, WF_QUEUE

log = logging.getLogger(__name__)

IO_CONCURRENCY = 8  # = the pool below: one connection per running activity


async def run_worker(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=IO_CONCURRENCY,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"timeout": 5},
    )
    tracing.instrument_engine(engine)
    # The mailbox fetch limit (3.1a: 80 a minute per Gmail mailbox) lives in Redis, shared
    # by every worker, as the API's limits are.
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
    )
    allow_fake = settings.app_env is not AppEnv.PROD
    try:
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        store = object_store_from_settings(settings)
        await store.ensure_bucket()
        activities = [
            *BankActivities(sessions).all(),
            *PollActivities(sessions, store, settings.bank_drop_dir).all(),
            *ErpActivities(sessions, kms_from_settings(settings), allow_fake=allow_fake).all(),
            *MailActivities(
                sessions,
                store,
                RateLimiter(redis),
                allow_fake=allow_fake,
                kms=kms_from_settings(settings),
                gmail=gmail_app_from_settings(settings),
            ).all(),
            # 4.0: the CRM sync, its daily check and the sales-hold rule.
            *CrmActivities(sessions, kms_from_settings(settings), allow_fake=allow_fake).all(),
            *DisputeActivities(sessions).all(),  # 3.6: open/escalate; 3.7: state, reminders
            # P2-11: an uploaded document whose indexing failed for good.
            *DocumentActivities(sessions, store).all(),
            # 4.1: the collection cases' scan, state machine and send (the tenant's mailbox).
            *CollectionActivities(
                sessions,
                mailbox_opener(
                    allow_fake=allow_fake,
                    kms=kms_from_settings(settings),
                    gmail=gmail_app_from_settings(settings),
                ),
            ).all(),
            # 3.7: the credit-note saga's steps (the tenant's ERP and mailbox, per call).
            *CreditNoteActivities(
                sessions,
                connection_opener(kms_from_settings(settings), allow_fake=allow_fake),
                mailbox_opener(
                    allow_fake=allow_fake,
                    kms=kms_from_settings(settings),
                    gmail=gmail_app_from_settings(settings),
                ),
            ).all(),
        ]
        async with AsyncExitStack() as stack:
            wf_worker = await stack.enter_async_context(
                Worker(
                    client,
                    task_queue=WF_QUEUE,
                    workflows=[
                        BankStatementIngest,
                        CashApplication,
                        BankStatementPoll,
                        ErpSync,
                        MailboxSync,
                        EmailIngest,
                        MailSubscriptionRenew,
                        DisputeTriage,
                        CreditNoteSaga,
                        CrmSync,
                        SalesHoldReview,
                        CollectionsScan,
                        CollectionCase,
                        DocumentIndex,  # P2-11: contracts and policies uploaded in the app
                    ],
                )
            )
            io_worker = await stack.enter_async_context(
                Worker(
                    client,
                    task_queue=IO_QUEUE,
                    activities=activities,
                    max_concurrent_activities=IO_CONCURRENCY,
                )
            )
            # 6.2: /livez = both workers still poll; /readyz = + Temporal and Postgres.
            health = await maybe_serve(
                settings.health_port,
                live={"workers": workers_check([wf_worker, io_worker])},
                ready={"temporal": temporal_check(client), "postgres": postgres_check(engine)},
            )
            if health is not None:
                stack.push_async_callback(health.close)
            log.info("worker started", extra={"queues": [WF_QUEUE, IO_QUEUE]})
            await stop.wait()
            log.info("worker stopping")
    finally:
        await redis.aclose()
        await engine.dispose()
        tracing.shutdown_tracing()


def main() -> None:
    settings = load_settings()
    configure_logging(settings.log_level, "worker-workflows")
    tracing.configure_tracing(settings, "worker-workflows")
    stop = asyncio.Event()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            # Windows has no add_signal_handler: Ctrl+C raises KeyboardInterrupt instead.
            with suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await run_worker(settings, stop)

    with suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()
