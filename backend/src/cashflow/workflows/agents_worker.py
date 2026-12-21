"""The `worker-agents` process (BLUEPRINT 9.1): polls only the `llm` task queue.

    make agents        (= uv run python -m cashflow.workflows.agents_worker)

A separate process from `worker-workflows` on purpose: model calls take seconds and are
limited by the provider, database work takes milliseconds. Kept apart, a slow or rate-limited
provider never holds up database work, and each fleet is sized on its own:
`LLM_CONCURRENCY` (4) model calls at once here, whatever the `io` fleet does.

The gateway is the only way to a model (CLAUDE.md): tiers, budgets, breakers, record/replay
and `llm_usage` all apply. `LLM_MODE` decides replay (tests, CI), record or live.

3.4: the embedding model runs **in this process** (`LocalEmbedder`, CPU), loaded on the
first email it embeds (~2.7 GB of RAM for BAAI/bge-m3), never in replay. Live or record
mode needs the `embed` dependency group (`uv sync --group embed`). `LOCAL_EMBEDDINGS=false`
(3.10, the 8 GB laptop's live demo) keeps the model out of this process: the embedding
steps then fail fast and the workflows go on without the vector (they are best effort).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import time
from contextlib import suppress

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.client import Client
from temporalio.worker import Worker

from cashflow.config import Settings, load_settings
from cashflow.db.enums import LlmMode
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers.local_embed import LocalEmbedder
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.observability import tracing
from cashflow.observability.health import (
    maybe_serve,
    postgres_check,
    temporal_check,
    workers_check,
)
from cashflow.observability.logs import configure_logging
from cashflow.storage.objects import object_store_from_settings
from cashflow.workflows.activities import AiActivities
from cashflow.workflows.collections_activities import CollectionAiActivities
from cashflow.workflows.dispute_activities import DisputeAiActivities
from cashflow.workflows.document_activities import DocumentAiActivities
from cashflow.workflows.mail_activities import MailAiActivities
from cashflow.workflows.policies import LLM_CONCURRENCY, LLM_QUEUE

log = logging.getLogger(__name__)


def embedder_for(settings: Settings) -> LocalEmbedder | None:
    """The local embedding model, loaded lazily: none in replay (recorded vectors) and none
    with `LOCAL_EMBEDDINGS=false` (3.10: the embedding steps then fail fast, best effort)."""
    if settings.llm_mode is LlmMode.REPLAY or not settings.local_embeddings:
        return None
    return LocalEmbedder()


async def run_agents(settings: Settings, stop: asyncio.Event) -> None:
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=LLM_CONCURRENCY,
        max_overflow=2,  # the usage rows of the gateway share it
        pool_pre_ping=True,
        connect_args={"timeout": 5},
    )
    tracing.instrument_engine(engine)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    providers = providers_from_settings(settings)
    embedder = embedder_for(settings)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        gateway = build_gateway(settings, sessions, redis, providers, embedder=embedder)
        if embedder is not None:
            # P2-12b: load bge-m3 before taking tasks, so the first dispute's 60 s agent
            # budget doesn't pay the load (inside the startup probe's 120 s).
            started = time.perf_counter()
            await gateway.warm_embeddings()
            log.info(
                "embedding model loaded",
                extra={"seconds": round(time.perf_counter() - started, 1)},
            )
        # P2-11: an uploaded contract or policy is read back from object storage here.
        store = object_store_from_settings(settings)
        await store.ensure_bucket()
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        async with Worker(
            client,
            task_queue=LLM_QUEUE,
            # 2.4: the bank-line AI step; 3.2-3.4: the email classifier, extractor, embedder;
            # 3.6: the dispute agent; P2-11: uploaded documents.
            activities=[
                *AiActivities(sessions, gateway).all(),
                *MailAiActivities(sessions, gateway).all(),
                *DisputeAiActivities(sessions, gateway).all(),
                *CollectionAiActivities(sessions, gateway).all(),  # 4.1: reminder drafts
                # P2-11: an uploaded contract or policy parsed, summarized, its tree written.
                *DocumentAiActivities(sessions, gateway, store).all(),
            ],
            max_concurrent_activities=LLM_CONCURRENCY,
        ) as worker:
            # 6.2: /livez = the llm worker still polls; /readyz = + Temporal and Postgres.
            health = await maybe_serve(
                settings.health_port,
                live={"workers": workers_check([worker])},
                ready={"temporal": temporal_check(client), "postgres": postgres_check(engine)},
            )
            try:
                log.info(
                    "agents worker started", extra={"queue": LLM_QUEUE, "mode": settings.llm_mode}
                )
                await stop.wait()
                log.info("agents worker stopping")
            finally:
                if health is not None:
                    await health.close()
    finally:
        for p in providers.values():
            await p.aclose()
        if embedder is not None:
            await embedder.aclose()
        await redis.aclose()
        await engine.dispose()
        tracing.shutdown_tracing()


def main() -> None:
    settings = load_settings()
    configure_logging(settings.log_level, "worker-agents")
    tracing.configure_tracing(settings, "worker-agents")
    stop = asyncio.Event()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            # Windows has no add_signal_handler: Ctrl+C raises KeyboardInterrupt instead.
            with suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await run_agents(settings, stop)

    with suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()
