"""Re-publish a tenant's outbox rows to Kafka (phase 5.5; runbook events-kafka.md section 5).

    make outbox-backfill TENANT=rimalcrest SINCE=2026-12-02T10:00:00Z UNTIL=2026-12-02T10:30:00Z
    make outbox-backfill ... DRY=1        # list what would be sent, send nothing

**When:** Debezium never published some rows: the slot was dropped or `lost` (WAL past
`max_slot_wal_keep_size`), or rows were written before the slot existed (`snapshot.mode =
no_data`, 5.2). The rows are still in `outbox` (nothing deletes them yet), so the gap is closed
from there.

**What:** each row in `[SINCE, UNTIL)`, oldest first, becomes the message Debezium's outbox
router would have made (ADR-033): topic `cashflow.<aggregate_type>`, key = `partition_key`,
headers `id` / `tenant_id` / `event_type` / `schema_version` (+ `backfilled_by`), value = the
envelope. Published with our Java-compatible partitioner (`murmur2_random`), so each lands on
the partition its item's other events are on.

**Safe to repeat, safe to overlap:** a row that *was* published too is a redelivery for every
consumer: the inbox skips it. So choose the range wide, never narrow. Order: the backfilled
rows arrive after anything published since, so a consumer may see an item's events out of order
(the same caveat as a DLQ replay); run it as soon as the gap is found, before new traffic on the
same items if you can. One audit row per run in the tenant (`events.outbox_backfilled`, actor
platform). Tenant-scoped on purpose: it reads through RLS like any app code.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from typing import Any

from confluent_kafka import KafkaException, Producer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.config import Settings, load_settings
from cashflow.db.enums import ActorType
from cashflow.events.catalog import topic_for
from cashflow.events.kafka_run import producer_config
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

FLUSH_S = 30.0


def when(value: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{value!r}: give a time zone (e.g. Z or +04:00)")
    return t


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def message(row: Any) -> tuple[str, bytes, bytes, list[tuple[str, str | bytes | None]]]:
    """The outbox row as the 5.2 router publishes it: (topic, key, value, headers)."""
    envelope = {
        "event_id": str(row.id),
        "event_type": row.event_type,
        "schema_version": row.schema_version,
        "tenant_id": str(row.tenant_id),
        "occurred_at": iso(row.occurred_at),
        "partition_key": row.partition_key,
        "aggregate_type": row.aggregate_type,
        "aggregate_id": str(row.aggregate_id),
        "payload": row.payload,
    }
    headers: list[tuple[str, str | bytes | None]] = [
        ("id", str(row.id)),
        ("tenant_id", str(row.tenant_id)),
        ("event_type", row.event_type),
        ("schema_version", str(row.schema_version)),
        ("backfilled_by", "make outbox-backfill"),
    ]
    value = json.dumps(envelope, separators=(",", ":")).encode()
    return topic_for(row.aggregate_type), row.partition_key.encode(), value, headers


async def rows_between(
    sessions: async_sessionmaker[AsyncSession],
    tenant: Any,
    since: dt.datetime,
    until: dt.datetime,
) -> list[Any]:
    async with tenant_transaction(sessions, tenant) as s:
        return list(
            (
                await s.execute(
                    text(
                        "SELECT id, tenant_id, event_type, schema_version, aggregate_type,"
                        " aggregate_id, partition_key, occurred_at, payload FROM outbox"
                        " WHERE occurred_at >= :a AND occurred_at < :b ORDER BY occurred_at, id"
                    ),
                    {"a": since, "b": until},
                )
            ).all()
        )


def publish(settings: Settings, rows: list[Any]) -> int:
    producer = Producer(producer_config(settings))
    failed: list[Any] = []

    def delivered(err: Any, _msg: Any) -> None:
        if err is not None:
            failed.append(err)

    for row in rows:
        topic, key, value, headers = message(row)
        producer.produce(topic, key=key, value=value, headers=headers, on_delivery=delivered)
        producer.poll(0)
    left = producer.flush(FLUSH_S)
    if left or failed:
        raise KafkaException(failed[0] if failed else f"{left} message(s) not acknowledged")
    return len(rows)


async def backfill(
    settings: Settings, slug: str, since: dt.datetime, until: dt.datetime, dry: bool
) -> int:
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        found = [t for t in await list_active_tenants(sessions) if t.slug == slug]
        if not found:
            sys.exit(f"no active tenant {slug!r}")
        tenant = found[0].tenant_id
        rows = await rows_between(sessions, tenant, since, until)
        by_type: dict[str, int] = {}
        for r in rows:
            by_type[r.event_type] = by_type.get(r.event_type, 0) + 1
        print(f"{len(rows)} outbox row(s) of {slug} in [{iso(since)}, {iso(until)}): {by_type}")
        if dry or not rows:
            return 0
        sent = await asyncio.to_thread(publish, settings, rows)
        async with tenant_transaction(sessions, tenant) as s:
            await audit.append(
                s,
                tenant_id=tenant,
                actor_type=ActorType.PLATFORM,
                actor_id=None,
                action="events.outbox_backfilled",
                subject_type="tenant",
                subject_id=tenant,
                details={
                    "since": iso(since),
                    "until": iso(until),
                    "rows": sent,
                    "event_types": by_type,
                    "first_event": str(rows[0].id),
                    "last_event": str(rows[-1].id),
                },
            )
        print(f"published {sent} message(s); audited events.outbox_backfilled")
        return sent
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", required=True, help="the tenant's slug")
    parser.add_argument("--since", required=True, type=when, help="ISO time with a zone")
    parser.add_argument("--until", required=True, type=when, help="ISO time with a zone")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.until <= args.since:
        sys.exit("UNTIL must be after SINCE")
    asyncio.run(backfill(load_settings(), args.tenant, args.since, args.until, args.dry_run))


if __name__ == "__main__":
    main()
