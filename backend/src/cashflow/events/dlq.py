"""Read and replay a consumer's dead-letter topic (phase 5.3, ADR-034; runbook events-kafka.md).

    make dlq-list CONSUMER=erp-writer                 every message in cashflow.dlq.erp-writer
    make dlq-replay CONSUMER=erp-writer OFFSET=3      re-publish DLQ message 3 to its topic

**Replay** = after the cause is fixed (a code fix deployed, the ERP back, the data corrected),
the DLQ message's original key, value and headers (minus the `dlq.*` ones, plus
`replayed_from`) are published again to its **original topic**. Same key → same partition.
Every consumer group on that topic sees it again; each one's `inbox` row (if it ever handled
the event) makes it skip, so the effect still happens once. A replay is a person's decision
and is audited in the message's tenant (`events.dlq_replayed`, actor = platform). A message
with no valid tenant header is refused: no consumer could ever process it.

The reader never commits: listing changes nothing (its group `cashflow.tools.dlq` holds no
offsets). The DLQ topic has one partition, so an offset names one message.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys
import uuid
from dataclasses import dataclass
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, Consumer, KafkaException, Producer, TopicPartition
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.config import Settings, load_settings
from cashflow.db.enums import ActorType
from cashflow.events.bus import CONSUMERS
from cashflow.events.kafka_consumers import DLQ_HEADER, Raw, dlq_topic, header_map, tenant_of
from cashflow.events.kafka_run import producer_config, to_raw
from cashflow.tenancy.context import tenant_transaction

READ_TIMEOUT_S = 10.0


@dataclass(frozen=True, slots=True)
class DeadLetter:
    offset: int
    raw: Raw  # as stored in the DLQ (the original key and value, all headers)

    @property
    def headers(self) -> dict[str, str]:
        return header_map(self.raw.headers)

    def original(self) -> tuple[str, int, int]:
        h = self.headers
        return (
            h["dlq.original.topic"],
            int(h["dlq.original.partition"]),
            int(h["dlq.original.offset"]),
        )


def _reader(settings: Settings) -> Consumer:
    return Consumer(
        {
            "bootstrap.servers": settings.kafka_bootstrap_servers,
            "group.id": "cashflow.tools.dlq",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
        }
    )


def read_dlq(settings: Settings, consumer: str, offset: int | None = None) -> list[DeadLetter]:
    """Every message of the consumer's DLQ (or only the one at `offset`)."""
    topic = dlq_topic(consumer)
    reader = _reader(settings)
    try:
        low, high = reader.get_watermark_offsets(TopicPartition(topic, 0), timeout=READ_TIMEOUT_S)
        if offset is not None and not low <= offset < high:
            return []
        start = OFFSET_BEGINNING if offset is None else offset
        reader.assign([TopicPartition(topic, 0, start)])
        out: list[DeadLetter] = []
        last = high - 1 if offset is None else offset
        while high > low and (not out or out[-1].offset < last):
            msg = reader.poll(READ_TIMEOUT_S)
            if msg is None:
                break
            if msg.error():
                raise KafkaException(msg.error())
            out.append(DeadLetter(int(msg.offset() or 0), to_raw(msg)))
        return out if offset is None else [d for d in out if d.offset == offset]
    finally:
        reader.close()


def replay_headers(letter: DeadLetter, consumer: str) -> list[tuple[str, str | bytes | None]]:
    kept: list[tuple[str, str | bytes | None]] = [
        (k, v) for k, v in letter.raw.headers if not k.startswith(DLQ_HEADER)
    ]
    kept = [(k, v) for k, v in kept if k != "replayed_from"]
    return [*kept, ("replayed_from", f"{dlq_topic(consumer)}@{letter.offset}")]


def publish(settings: Settings, letter: DeadLetter, consumer: str) -> tuple[int, int]:
    """Re-publish to the original topic (same key → same partition); (partition, offset)."""
    topic, _, _ = letter.original()
    producer = Producer(producer_config(settings))
    result: dict[str, Any] = {}

    def delivered(err: Any, msg: Any) -> None:
        result["error"] = err
        if err is None:
            result["at"] = (int(msg.partition()), int(msg.offset()))

    producer.produce(
        topic,
        key=letter.raw.key,
        value=letter.raw.value,
        headers=replay_headers(letter, consumer),
        on_delivery=delivered,
    )
    producer.flush(15)
    if "at" not in result:
        raise KafkaException(result.get("error") or "no delivery report within 15 s")
    at: tuple[int, int] = result["at"]
    return at


async def audit_replay(
    settings: Settings, letter: DeadLetter, consumer: str, tenant: uuid.UUID, at: tuple[int, int]
) -> None:
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    h = letter.headers
    topic, partition, offset = letter.original()
    try:
        event_id: uuid.UUID | None = uuid.UUID(h["id"])
    except (KeyError, ValueError):
        event_id = None
    try:
        async with tenant_transaction(sessions, tenant) as s:
            await audit.append(
                s,
                tenant_id=tenant,
                actor_type=ActorType.PLATFORM,
                actor_id=None,
                action="events.dlq_replayed",
                subject_type="event",
                subject_id=event_id,
                details={
                    "consumer": consumer,
                    "dlq_topic": dlq_topic(consumer),
                    "dlq_offset": letter.offset,
                    "original": f"{topic}[{partition}]@{offset}",
                    "republished": f"{topic}[{at[0]}]@{at[1]}",
                    "event_type": h.get("event_type"),
                    "error_class": h.get("dlq.error.class"),
                    "replayed_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                },
            )
    finally:
        await engine.dispose()


def show(letter: DeadLetter) -> str:
    h = letter.headers
    topic, partition, offset = letter.original()
    return "\n".join(
        [
            f"@{letter.offset}  from {topic}[{partition}]@{offset}  key={h.get('dlq.original.key')}",
            f"   event {h.get('event_type', '?')} id={h.get('id', '?')}"
            f" tenant={h.get('tenant_id', '(none)')}",
            f"   {h.get('dlq.error.class')} ({h.get('dlq.error.kind')}): {h.get('dlq.error.message')}",
            f"   attempts {h.get('dlq.attempts')}, first {h.get('dlq.first.failure')},"
            f" last {h.get('dlq.last.failure')}"
            + (f"  [replayed from {h['replayed_from']}]" if "replayed_from" in h else ""),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "replay"):
        p = sub.add_parser(name)
        p.add_argument("consumer", choices=sorted(CONSUMERS))
        if name == "replay":
            p.add_argument("offset", type=int)
    args = parser.parse_args()
    settings = load_settings()

    if args.command == "list":
        letters = read_dlq(settings, args.consumer)
        print(f"{dlq_topic(args.consumer)}: {len(letters)} message(s)")
        for letter in letters:
            print(show(letter))
        return

    found = read_dlq(settings, args.consumer, args.offset)
    if not found:
        sys.exit(f"no message at offset {args.offset} in {dlq_topic(args.consumer)}")
    letter = found[0]
    tenant = tenant_of(letter.raw)
    if tenant is None:
        sys.exit("refused: the message has no valid tenant_id header, no consumer can process it")
    print(show(letter))
    at = publish(settings, letter, args.consumer)
    topic, _, _ = letter.original()
    print(f"replayed to {topic}[{at[0]}]@{at[1]}")
    asyncio.run(audit_replay(settings, letter, args.consumer, tenant, at))
    print("audited: events.dlq_replayed")


if __name__ == "__main__":
    main()
