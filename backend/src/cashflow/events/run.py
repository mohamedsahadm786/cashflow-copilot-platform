"""Run the Postgres-mode event bus: the outbox poller and the consumers (BLUEPRINT 3, 10.3).

    make events                                         poller + every consumer, one process
    uv run python -m cashflow.events.run --poller       only the poller (`outbox-poller`)
    uv run python -m cashflow.events.run --consumer signaller

On the laptop one process runs everything (8 GB). In production each is its own process and
can be scaled on its own: two pollers or two signallers never take the same rows
(`FOR UPDATE SKIP LOCKED`). Only for `EVENTS_BACKEND=postgres`; with Kafka, Debezium does the
poller's job and `run` refuses to start (5.2: no event delivered twice).

Each loop works without pause while there is work, and sleeps 500 ms when there isn't
(BLUEPRINT 10.3). Ctrl+C / SIGTERM stops it; an unfinished delivery is simply claimed again
after its lease.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.client import Client

from cashflow.collections.relay import CollectionsRelay
from cashflow.config import AppEnv, EventsBackend, Settings, load_settings
from cashflow.events.bus import (
    CLAIM_BATCH,
    CONSUMERS,
    DISPATCH_BATCH,
    Handler,
    consume_once,
    dispatch_once,
)
from cashflow.events.erp_writer import ErpWriter, OpenErp, connection_opener
from cashflow.events.signaller import Signaller
from cashflow.observability import tracing
from cashflow.observability.health import Heartbeat, heartbeat_check, maybe_serve
from cashflow.observability.logs import configure_logging
from cashflow.security.envelope import kms_from_settings

log = logging.getLogger(__name__)

IDLE_S = 0.5
ERROR_PAUSE_S = 5.0  # the database or Temporal is down: don't spin
# 6.2 health (HEALTH_PORT): a loop turns every 0.5-5 s, so a loop silent for LIVE_STALE_S is
# stuck (restart the pod); one without a successful step for READY_STALE_S can't reach its
# dependencies (not ready, no restart). Generous: one step may wait on a slow ERP call.
LIVE_STALE_S = 120.0
READY_STALE_S = 60.0


async def loop(
    name: str,
    step: Callable[[], Awaitable[int]],
    full: int,
    stop: asyncio.Event,
    beat: Heartbeat | None = None,
) -> None:
    """Call `step` until stopped; no pause after a full batch (more is waiting)."""
    while not stop.is_set():
        try:
            n = await step()
        except Exception:
            log.exception("event loop step failed", extra={"loop": name})
            n, pause = 0, ERROR_PAUSE_S
            if beat is not None:
                beat.beat(ok=False)
        else:
            pause = 0.0 if n >= full else IDLE_S
            if beat is not None:
                beat.beat(ok=True)
        if pause:
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), pause)


class WrongBackend(RuntimeError):
    """The Postgres relay asked to run while Debezium owns the outbox (no double delivery)."""


def require_postgres_backend(settings: Settings) -> None:
    """5.2 (ADR-033): with `EVENTS_BACKEND=kafka`, Debezium publishes every outbox insert.
    The poller would deliver the same events a second time through `event_deliveries`,
    so neither it nor the Postgres-mode consumers may start."""
    if settings.events_backend is not EventsBackend.POSTGRES:
        raise WrongBackend(
            "EVENTS_BACKEND is not 'postgres': with Kafka, Debezium publishes the outbox"
        )


async def build_handlers(
    settings: Settings, consumers: list[str], open_erp: OpenErp | None = None
) -> list[Handler]:
    """The consumers' handlers, the same objects for both backends (5.3: no forked business
    logic). `open_erp` replaces the ERP writer's connection opener (the 5.3 fault injection
    wraps the real one); default: the tenant's ERP connection."""
    handlers: list[Handler] = []
    if "erp-writer" in consumers:
        handlers.append(
            ErpWriter(
                open_erp
                or connection_opener(
                    kms_from_settings(settings), allow_fake=settings.app_env is not AppEnv.PROD
                )
            )
        )
    if "signaller" in consumers or "collections" in consumers:
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        if "signaller" in consumers:
            handlers.append(Signaller(client))
        if "collections" in consumers:  # 4.1
            handlers.append(CollectionsRelay(client))
    return handlers


async def run(settings: Settings, poller: bool, consumers: list[str], stop: asyncio.Event) -> None:
    require_postgres_backend(settings)  # before any connection: nothing is claimed
    engine = create_async_engine(
        settings.database_url.get_secret_value(), pool_size=2 + len(consumers), max_overflow=2
    )
    tracing.instrument_engine(engine)
    sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    health = None
    try:
        tasks = []
        beats: list[Heartbeat] = []
        if poller:
            beats.append(Heartbeat("poller"))
            tasks.append(
                loop("poller", lambda: dispatch_once(sessions), DISPATCH_BATCH, stop, beats[-1])
            )
        for handler in await build_handlers(settings, consumers):

            async def step(h: Handler = handler) -> int:
                return await consume_once(sessions, h)

            beats.append(Heartbeat(handler.name))
            tasks.append(loop(handler.name, step, CLAIM_BATCH, stop, beats[-1]))
        # 6.2: /livez = every loop still turns; /readyz = every loop had a successful step.
        health = await maybe_serve(
            settings.health_port,
            live={"loops": heartbeat_check(beats, LIVE_STALE_S)},
            ready={"loops_ok": heartbeat_check(beats, READY_STALE_S, ok_only=True)},
        )
        log.info("event bus started", extra={"poller": poller, "consumers": consumers})
        await asyncio.gather(*tasks)
    finally:
        if health is not None:
            await health.close()
        await engine.dispose()
        tracing.shutdown_tracing()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--poller", action="store_true", help="run the outbox poller")
    parser.add_argument("--consumer", action="append", choices=sorted(CONSUMERS), default=[])
    args = parser.parse_args()
    everything = not args.poller and not args.consumer
    poller = args.poller or everything
    consumers = sorted(CONSUMERS) if everything else args.consumer

    settings = load_settings()
    configure_logging(settings.log_level, "events")
    tracing.configure_tracing(settings, "events")
    try:
        require_postgres_backend(settings)
    except WrongBackend as exc:
        sys.exit(str(exc))
    stop = asyncio.Event()

    async def go() -> None:
        loop_ = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            # Windows has no add_signal_handler: Ctrl+C raises KeyboardInterrupt instead.
            with suppress(NotImplementedError):
                loop_.add_signal_handler(sig, stop.set)
        await run(settings, poller, consumers, stop)

    with suppress(KeyboardInterrupt):
        asyncio.run(go())


if __name__ == "__main__":
    main()
