"""Run the Kafka-mode consumers (`EVENTS_BACKEND=kafka`, phase 5.3, ADR-034).

    make kafka-consumers                         every consumer, one process (the laptop)
    make kafka-consumers CONSUMER=erp-writer     one consumer (production: one per Deployment)

One consumer group per consumer (`cashflow.<consumer>`), subscribed to the topics of the event
types it handles (`catalog.topics_for`). The loop (`kafka_consumers.ConsumerLoop`) is the
same for each; this module plugs in the real client: confluent-kafka's asyncio consumer
(`AIOConsumer`, librdkafka underneath) and a plain idempotent producer for the DLQ.

**Why one process on the laptop:** each extra Python process costs ~120 MB (SQLAlchemy,
Temporal, OTel imported); librdkafka's own buffers are capped here at ~1 MB per consumer
(`queued.max.messages.kbytes`; its default is 64 MB). Three groups in one process ≈ one
process. In production each consumer is its own Deployment, scaled up to its topics'
partition count.

Ctrl+C / SIGTERM: stop polling, let the message in hand finish (its Postgres commit and its
offset commit), leave the group (the revoke callback commits what is done), exit. A second
Ctrl+C exits at once (a redelivery + the inbox cover it).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from confluent_kafka import KafkaError, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient
from confluent_kafka.aio import AIOConsumer
from confluent_kafka.cimpl import NewTopic
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.config import (
    AppEnv,
    EventsBackend,
    KafkaSecurityProtocol,
    Settings,
    load_settings,
)
from cashflow.events.bus import CONSUMERS
from cashflow.events.catalog import topics_for
from cashflow.events.erp_writer import connection_opener
from cashflow.events.kafka_consumers import (
    TP,
    ConsumerLoop,
    Faults,
    Raw,
    dlq_topic,
    flaky_opener,
    group_id,
    outage_opener,
)
from cashflow.events.run import build_handlers
from cashflow.observability import tracing
from cashflow.observability.health import flag_check, maybe_serve, postgres_check
from cashflow.observability.logs import configure_logging
from cashflow.security.envelope import kms_from_settings

log = logging.getLogger(__name__)

POLL_S = 1.0  # a stop is noticed within this


class MissingTopics(RuntimeError):
    """A topic this process needs is not there (or its user may not describe it)."""


class WrongBackend(RuntimeError):
    """Kafka consumers asked to run while the Postgres poller is the delivery road."""


def require_kafka_backend(settings: Settings) -> None:
    """The mirror of `run.require_postgres_backend`: one delivery road at a time. (Both at
    once would still handle each event once, the inbox is shared, but twice the work.)"""
    if settings.events_backend is not EventsBackend.KAFKA:
        raise WrongBackend(
            "EVENTS_BACKEND is not 'kafka': with Postgres, `make events` delivers the outbox"
        )


def connection(settings: Settings) -> dict[str, Any]:
    """Where the brokers are and how we prove who we are: the one place every Kafka client
    of ours (consumers, the DLQ producer, `dlq` / `backfill` tools, proofs, the drill) gets
    its connection settings from.

    On Windows `localhost` resolves to ::1 first and the Compose broker listens on IPv4 only:
    librdkafka then spends 2 s per try on ::1 (the 5.3 proof's first run timed out on it), so
    a localhost address is pinned to IPv4.

    6.2b (ADR-038): on Kubernetes the only listener is TLS + SCRAM-SHA-512 (`SASL_SSL`), the
    server's certificate checked against the Strimzi cluster CA and its host name
    (librdkafka's `ssl.endpoint.identification.algorithm` defaults to `https` since 2.0)."""
    conf: dict[str, Any] = {"bootstrap.servers": settings.kafka_bootstrap_servers}
    if "localhost" in settings.kafka_bootstrap_servers:
        conf["broker.address.family"] = "v4"
    protocol = settings.kafka_security_protocol
    if protocol is not KafkaSecurityProtocol.PLAINTEXT:
        conf["security.protocol"] = protocol.value
    if protocol in (KafkaSecurityProtocol.SASL_SSL, KafkaSecurityProtocol.SASL_PLAINTEXT):
        password = settings.kafka_sasl_password
        conf["sasl.mechanism"] = settings.kafka_sasl_mechanism.value
        conf["sasl.username"] = settings.kafka_sasl_username or ""
        conf["sasl.password"] = password.get_secret_value() if password else ""
    if protocol in (KafkaSecurityProtocol.SSL, KafkaSecurityProtocol.SASL_SSL):
        conf["ssl.endpoint.identification.algorithm"] = "https"
        if settings.kafka_ssl_ca_location is not None:
            conf["ssl.ca.location"] = str(settings.kafka_ssl_ca_location)
    return conf


def consumer_config(settings: Settings, consumer: str) -> dict[str, Any]:
    """librdkafka settings (https://github.com/confluentinc/librdkafka/blob/v2.16.0/CONFIGURATION.md)."""
    return connection(settings) | {
        "group.id": group_id(consumer),
        "client.id": f"cashflow-{consumer}-{os.getpid()}",
        # Offsets are ours: committed by hand, after the Postgres commit, never in the background.
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        # A new group starts at the oldest kept message (7 days): it misses nothing it should
        # see; the inbox skips what the Postgres road already handled under the same name.
        "auto.offset.reset": "earliest",
        "isolation.level": "read_committed",
        # Retries in place can hold one message ~31 s; far inside the 5-minute poll limit.
        "max.poll.interval.ms": 300_000,
        "session.timeout.ms": settings.kafka_session_timeout_ms,
        # RAM: librdkafka pre-fetches up to 64 MB per consumer by default; our events are small.
        "queued.max.messages.kbytes": 1024,
        "fetch.max.bytes": 1_048_576,
        "allow.auto.create.topics": False,
    }


def producer_config(settings: Settings) -> dict[str, Any]:
    return connection(settings) | {
        "client.id": f"cashflow-dlq-{os.getpid()}",
        "acks": "all",
        "enable.idempotence": True,  # a retried send is written once, in order
        # Debezium (Java) hashes keys with murmur2; librdkafka's default is CRC32. A replay must
        # land on the partition the original went to (found by the 5.3 proof: same key, other
        # partition), so every producer of ours uses the Java-compatible partitioner.
        "partitioner": "murmur2_random",
        "linger.ms": 0,
    }


def to_raw(msg: Any) -> Raw:
    return Raw(
        topic=str(msg.topic()),
        partition=int(msg.partition()),
        offset=int(msg.offset()),
        key=msg.key(),
        value=msg.value(),
        headers=tuple((k, v or b"") for k, v in (msg.headers() or [])),
    )


def _check(results: list[TopicPartition] | None) -> None:
    for tp in results or []:
        if tp.error is not None:
            raise KafkaException(tp.error)


class KafkaSource:
    """`Source` on confluent-kafka's `AIOConsumer` (blocking calls run in its worker threads)."""

    def __init__(self, consumer: AIOConsumer) -> None:
        self._consumer = consumer

    async def subscribe(
        self,
        topics: list[str],
        revoked: Callable[[list[TP]], Awaitable[dict[TP, int]]],
        lost: Callable[[list[TP]], None],
    ) -> None:
        async def on_assign(consumer: AIOConsumer, partitions: list[TopicPartition]) -> None:
            del consumer
            log.info("partitions assigned", extra={"partitions": _names(partitions)})

        async def on_revoke(consumer: AIOConsumer, partitions: list[TopicPartition]) -> None:
            offsets = await revoked([(p.topic, p.partition) for p in partitions])
            if offsets:  # what is done in Postgres, committed before another member reads on
                try:
                    _check(await consumer.commit(offsets=_tps(offsets), asynchronous=False))
                except KafkaException as exc:
                    log.warning("commit on revoke failed", extra={"error": str(exc)[:300]})
            log.info("partitions revoked", extra={"partitions": _names(partitions)})

        async def on_lost(consumer: AIOConsumer, partitions: list[TopicPartition]) -> None:
            del consumer
            lost([(p.topic, p.partition) for p in partitions])
            log.warning("partitions lost", extra={"partitions": _names(partitions)})

        await self._consumer.subscribe(
            topics, on_assign=on_assign, on_revoke=on_revoke, on_lost=on_lost
        )

    async def next(self, timeout_s: float) -> Raw | None:
        msg = await self._consumer.poll(timeout_s)
        if msg is None:
            return None
        if err := msg.error():
            if err.fatal():
                raise KafkaException(err)
            if err.code() != KafkaError._PARTITION_EOF:
                log.warning("kafka consumer error", extra={"error": str(err)[:300]})
            return None
        return to_raw(msg)

    async def commit(self, offsets: Mapping[TP, int]) -> None:
        _check(await self._consumer.commit(offsets=_tps(offsets), asynchronous=False))

    async def pause(self) -> None:
        """librdkafka stops fetching them and drops what it pre-fetched; a resume fetches
        from the position after the last message handed to us (5.5 breaker pause)."""
        if parts := await self._consumer.assignment():
            await self._consumer.pause(parts)

    async def resume(self) -> None:
        if parts := await self._consumer.assignment():
            await self._consumer.resume(parts)

    async def rewind(self, raw: Raw) -> None:
        await self._consumer.seek(TopicPartition(raw.topic, raw.partition, raw.offset))

    async def close(self) -> None:
        await self._consumer.close()


def _tps(offsets: Mapping[TP, int]) -> list[TopicPartition]:
    return [TopicPartition(t, p, o) for (t, p), o in offsets.items()]


def _names(partitions: list[TopicPartition]) -> list[str]:
    return [f"{p.topic}[{p.partition}]" for p in partitions]


class KafkaSink:
    """`Sink`: one idempotent producer (acks=all) for every DLQ; `publish` waits for the ack."""

    def __init__(self, settings: Settings, timeout_s: float = 15.0) -> None:
        self._producer = Producer(producer_config(settings))
        self._timeout_s = timeout_s

    async def publish(
        self, topic: str, key: bytes | None, value: bytes | None, headers: list[tuple[str, bytes]]
    ) -> None:
        outcome: dict[str, Any] = {}

        def delivered(err: KafkaError | None, msg: Any) -> None:
            outcome["error"], outcome["offset"] = err, None if err else msg.offset()

        sent: list[tuple[str, str | bytes | None]] = list(headers)
        self._producer.produce(topic, value=value, key=key, headers=sent, on_delivery=delivered)
        left = await asyncio.to_thread(self._producer.flush, self._timeout_s)
        if left or outcome.get("error") or "offset" not in outcome:
            raise KafkaException(outcome.get("error") or KafkaError(KafkaError._TIMED_OUT))

    def close(self) -> None:
        self._producer.flush(5)


def ensure_topics(settings: Settings, topics: list[str], dlqs: list[str]) -> list[str]:
    """Create the missing topics (the broker has `auto.create.topics.enable=false`). Source
    topics as Debezium would make them; a DLQ gets 1 partition, so an offset names one
    message. Production: topics are infrastructure (IaC); this is a no-op there."""
    admin = AdminClient(connection(settings))
    existing = set(admin.list_topics(timeout=15).topics)
    if not settings.kafka_create_topics:
        # 6.2b: topics are code (KafkaTopic resources). The metadata lists only the topics
        # this user may describe, so a missing one is either not declared or not granted:
        # both are deploy errors, named here instead of a silent empty subscription.
        missing = sorted((set(topics) | set(dlqs)) - existing)
        if missing:
            raise MissingTopics(
                f"topics missing or not granted to this Kafka user: {', '.join(missing)} "
                "(declare them as KafkaTopic resources with the user's ACLs, or set "
                "KAFKA_CREATE_TOPICS=true on a laptop broker)"
            )
        return []
    rf = settings.kafka_replication_factor
    new = [
        NewTopic(t, num_partitions=settings.kafka_topic_partitions, replication_factor=rf)
        for t in topics
        if t not in existing
    ] + [NewTopic(t, num_partitions=1, replication_factor=rf) for t in dlqs if t not in existing]
    for topic, future in (admin.create_topics(new) if new else {}).items():
        try:
            future.result(timeout=30)
        except KafkaException as exc:
            if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
        log.info("topic created", extra={"topic": topic})
    return [t.topic for t in new]


async def run(settings: Settings, consumers: list[str], stop: asyncio.Event) -> None:
    require_kafka_backend(settings)
    faults = Faults.from_env(os.environ, settings.app_env)
    open_erp = None
    if faults.consumer == "erp-writer" and (faults.erp_failures or faults.erp_down_file):
        real = connection_opener(
            kms_from_settings(settings), allow_fake=settings.app_env is not AppEnv.PROD
        )
        open_erp = (
            flaky_opener(real, faults.erp_failures, faults.erp_unattributed)
            if faults.erp_failures
            else outage_opener(real, Path(str(faults.erp_down_file)))
        )
    subscriptions = {c: topics_for(CONSUMERS[c]) for c in consumers}
    await asyncio.to_thread(
        ensure_topics,
        settings,
        sorted({t for ts in subscriptions.values() for t in ts}),
        [dlq_topic(c) for c in consumers],
    )
    engine = create_async_engine(
        settings.database_url.get_secret_value(), pool_size=2 + len(consumers), max_overflow=2
    )
    tracing.instrument_engine(engine)
    sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    sink = KafkaSink(settings)
    sources: list[KafkaSource] = []
    health = None
    try:
        loops: list[asyncio.Task[None]] = []
        for handler in await build_handlers(settings, consumers, open_erp):
            # Two worker threads: one for poll/commit, one for a commit made from inside a
            # rebalance callback (AIOConsumer admits that re-entrant call).
            source = KafkaSource(
                AIOConsumer(consumer_config(settings, handler.name), max_workers=2)
            )
            sources.append(source)
            loop = ConsumerLoop(
                handler, CONSUMERS[handler.name], sessions, source, sink, stop, faults=faults
            )
            await source.subscribe(subscriptions[handler.name], loop.revoked, loop.lost)
            loops.append(asyncio.create_task(loop.run(POLL_S), name=f"kafka:{handler.name}"))
            log.info(
                "kafka consumer started",
                extra={
                    "consumer": handler.name,
                    "group": group_id(handler.name),
                    "topics": subscriptions[handler.name],
                    "dlq": dlq_topic(handler.name),
                },
            )
        # 6.2: /livez = every consumer loop still runs (a paused consumer waiting for its
        # dependency is alive: its breaker owns that wait); /readyz = + Postgres answers.
        health = await maybe_serve(
            settings.health_port,
            live={"loops": flag_check("a consumer loop", lambda: not any(t.done() for t in loops))},
            ready={"postgres": postgres_check(engine)},
        )
        await asyncio.gather(*loops)
    finally:
        if health is not None:
            await health.close()
        for source in sources:  # leaving the group runs on_revoke: done offsets committed
            with suppress(Exception):
                await source.close()
        sink.close()
        await engine.dispose()
        tracing.shutdown_tracing()
        log.info("kafka consumers stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--consumer", action="append", choices=sorted(CONSUMERS), default=[])
    args = parser.parse_args()
    consumers = args.consumer or sorted(CONSUMERS)

    settings = load_settings()
    configure_logging(settings.log_level, "events-kafka")
    tracing.configure_tracing(settings, "events-kafka")
    try:
        require_kafka_backend(settings)
    except WrongBackend as exc:
        sys.exit(str(exc))
    stop = asyncio.Event()

    async def go() -> None:
        loop_ = asyncio.get_running_loop()

        def on_signal(*_: object) -> None:
            if stop.is_set():  # the second Ctrl+C: don't wait
                os._exit(130)
            log.info("stopping: finishing the message in hand")
            loop_.call_soon_threadsafe(stop.set)

        # signal.signal works on Windows too (Ctrl+C); it replaces asyncio.run's own SIGINT
        # handler, which would cancel the message in hand instead of letting it finish.
        signal.signal(signal.SIGINT, on_signal)
        for name in ("SIGTERM", "SIGBREAK"):  # SIGBREAK: Ctrl+Break on Windows
            with suppress(AttributeError, ValueError, OSError):
                signal.signal(getattr(signal, name), on_signal)
        await run(settings, consumers, stop)

    with suppress(KeyboardInterrupt):
        asyncio.run(go())


if __name__ == "__main__":
    main()
