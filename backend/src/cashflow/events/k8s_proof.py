"""The in-cluster half of the 6.2b proof (`scripts/k3d_events_proof.py` drives it with
`kubectl exec`). Each subcommand does one step inside a pod of the cluster, with that pod's
own settings and Kafka credentials, and prints one JSON line (the host script judges it).

    python -m cashflow.events.k8s_proof prepare
    python -m cashflow.events.k8s_proof change --invoice <id>
    python -m cashflow.events.k8s_proof wait --event <id> [--timeout 180]
    python -m cashflow.events.k8s_proof duplicate --event <id>
    python -m cashflow.events.k8s_proof poison --timeout 180
    python -m cashflow.events.k8s_proof acl          (in a consumer's pod: its own user)
    python -m cashflow.events.k8s_proof plaintext    (anywhere with the Kafka road)

The proof pod runs as `cashflow-ops` (the replay / backfill tools' user: write the event
topics, read the DLQs); `acl` runs in the erp-writer's pod as `cashflow-erp-writer`. The
domain change is the same as the 5.3 proof's (`kafka_consumers_proof.change`: a controller
approves a payment proposal and it is applied, one transaction, as the API does), in its own
tenant `kafka-consumers-proof`, against the fake corpus ERP (dev / CI only).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from typing import Any

from confluent_kafka import Consumer, KafkaError, KafkaException, Producer, TopicPartition
from confluent_kafka.admin import AdminClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.config import KafkaSecurityProtocol, Settings, load_settings
from cashflow.events import backfill, dlq
from cashflow.events.bus import CONSUMERS
from cashflow.events.kafka_consumers import dlq_topic, group_id
from cashflow.events.kafka_consumers_proof import Facts, change, prepare
from cashflow.events.kafka_proof import Proof
from cashflow.events.kafka_run import connection, producer_config
from cashflow.tenancy.context import tenant_transaction

TOPIC = "cashflow.invoice"
POLL_S = 2.0


def out(**facts: Any) -> None:
    sys.stdout.write(json.dumps(facts, default=str) + "\n")
    sys.stdout.flush()


def sessions_for(settings: Settings) -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_size=2)
    return async_sessionmaker(engine, expire_on_commit=False)


async def proof_of(sessions: async_sessionmaker[AsyncSession]) -> tuple[Proof, uuid.UUID]:
    p, invoice, _ = await prepare(sessions)
    return p, invoice


# ------------------------------------------------------------------ (a) + (b): the road
async def cmd_prepare(settings: Settings) -> None:
    p, invoice = await proof_of(sessions_for(settings))
    out(tenant=p.tenant_id, invoice=invoice)


async def cmd_change(settings: Settings, invoice: uuid.UUID) -> None:
    p, _ = await proof_of(sessions_for(settings))
    started = time.time()
    event = await change(p, invoice)
    out(event=event, committed_at=started)


async def counts(f: Facts, event: uuid.UUID) -> dict[str, int]:
    found = {c: await f.inbox(event, c) for c in sorted(CONSUMERS)}
    found["registered"] = await f.registered(event)
    return found


async def cmd_wait(settings: Settings, event: uuid.UUID, timeout: float) -> None:
    """Until each consumer has an inbox row for the event and the ERP has its payment."""
    p, _ = await proof_of(sessions_for(settings))
    f = Facts(p)
    started = time.monotonic()
    seen = await counts(f, event)
    while time.monotonic() - started < timeout and not all(seen.values()):
        await asyncio.sleep(POLL_S)
        seen = await counts(f, event)
    out(
        event=event,
        counts=seen,
        waited_s=round(time.monotonic() - started, 1),
        latency_ms=await f.latency_ms(event) if seen.get("erp-writer") else None,
    )


async def cmd_duplicate(settings: Settings, event: uuid.UUID) -> None:
    """Publish the event's outbox row again, exactly as the router does (backfill's message:
    same topic, key, value; murmur2 = the same partition), as the ops user."""
    p, _ = await proof_of(sessions_for(settings))
    async with tenant_transaction(p.sessions, p.tenant_id) as s:
        row = (
            await s.execute(
                text(
                    "SELECT id, tenant_id, event_type, schema_version, aggregate_type,"
                    " aggregate_id, partition_key, occurred_at, payload FROM outbox WHERE id = :e"
                ),
                {"e": event},
            )
        ).one()
    sent = await asyncio.to_thread(backfill.publish, settings, [row])
    out(event=event, republished=sent, topic=backfill.message(row)[0])


# ------------------------------------------------------------------ (c): poison -> DLQ
def high_watermarks(settings: Settings) -> dict[str, int]:
    reader = Consumer(connection(settings) | {"group.id": "cashflow.tools.proof"})
    try:
        return {
            c: reader.get_watermark_offsets(TopicPartition(dlq_topic(c), 0), timeout=15)[1]
            for c in sorted(CONSUMERS)
        }
    finally:
        reader.close()


async def cmd_poison(settings: Settings, timeout: float) -> None:
    """Unreadable JSON with a valid tenant header on cashflow.invoice (all three consumers read
    it): each must dead-letter it at once (no retry), and one task opens for the tenant."""
    p, _ = await proof_of(sessions_for(settings))
    before = high_watermarks(settings)
    producer = Producer(producer_config(settings))
    at: dict[str, Any] = {}

    def delivered(err: Any, msg: Any) -> None:
        at["error"] = err
        if err is None:
            at["where"] = (msg.topic(), msg.partition(), msg.offset())

    marker = uuid.uuid4().hex
    producer.produce(
        TOPIC,
        key=f"{p.tenant_id}:poison-{marker}".encode(),
        value=b"{not json at all " + marker.encode(),
        headers=[("tenant_id", str(p.tenant_id)), ("event_type", "ar.payment.applied")],
        on_delivery=delivered,
    )
    producer.flush(15)
    if "where" not in at:
        out(error=str(at.get("error") or "no delivery report"))
        return
    topic, partition, offset = at["where"]
    key = f"{topic}:{partition}:{offset}"
    started = time.monotonic()
    after = before
    while time.monotonic() - started < timeout:
        after = high_watermarks(settings)
        if all(after[c] > before[c] for c in after):
            break
        await asyncio.sleep(POLL_S)
    letters: dict[str, dict[str, str]] = {}
    for c in sorted(CONSUMERS):
        for letter in await asyncio.to_thread(dlq.read_dlq, settings, c, after[c] - 1):
            h = letter.headers
            letters[c] = {
                k: h.get(k, "")
                for k in (
                    "dlq.original.topic",
                    "dlq.original.offset",
                    "dlq.error.kind",
                    "dlq.attempts",
                )
            }
    tasks = await Facts(p).tasks(key)
    out(
        poison=key,
        dlq_before=before,
        dlq_after=after,
        letters=letters,
        tasks=len(tasks),
        consumers_on_task=sorted((tasks[0][1] or {}).get("consumers", [])) if tasks else [],
        waited_s=round(time.monotonic() - started, 1),
    )


# ------------------------------------------------------------------ (e) + (f): the gates
def acl_probe(settings: Settings, other_topic: str) -> dict[str, Any]:
    """With this pod's own user: what it must be able to do, and what it must not."""
    result: dict[str, Any] = {"user": settings.kafka_sasl_username}
    meta = AdminClient(connection(settings)).list_topics(timeout=15)
    result["visible_topics"] = sorted(t for t in meta.topics if not t.startswith("__"))
    # 1. read another consumer's topic (assign: no group needed to ask for the data)
    reader = Consumer(
        connection(settings) | {"group.id": group_id("acl-probe"), "enable.auto.commit": False}
    )
    reader.assign([TopicPartition(other_topic, 0, 0)])
    denied_read = ""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not denied_read:
        msg = reader.poll(1.0)
        err = msg.error() if msg is not None else None
        if err is not None:
            denied_read = err.name()
        elif msg is not None:
            denied_read = "READ ALLOWED"
    reader.close()
    result["read_other_topic"] = denied_read or "no answer"
    # 2. write an event topic (only Debezium and the ops tools may)
    producer = Producer(producer_config(settings) | {"message.timeout.ms": 15000})
    outcome: dict[str, Any] = {}
    producer.produce(
        TOPIC,
        key=b"acl-probe",
        value=b"{}",
        on_delivery=lambda err, _m: outcome.update(error=err.name() if err else "WRITE ALLOWED"),
    )
    producer.flush(20)
    result["write_event_topic"] = outcome.get("error", "no answer")
    return result


def cmd_acl(settings: Settings, other_topic: str) -> None:
    out(**acl_probe(settings, other_topic))


def try_metadata(conf: dict[str, Any]) -> str:
    try:
        AdminClient(conf | {"socket.timeout.ms": 5000}).list_topics(timeout=10)
    except KafkaException as exc:
        err = exc.args[0]
        return err.name() if isinstance(err, KafkaError) else str(err)[:120]
    return "CONNECTED"


def cmd_plaintext(settings: Settings) -> None:
    """No road into the cluster without TLS + a valid SCRAM login."""
    base = {"bootstrap.servers": settings.kafka_bootstrap_servers}
    host = settings.kafka_bootstrap_servers.rsplit(":", 1)[0]
    ca = str(settings.kafka_ssl_ca_location) if settings.kafka_ssl_ca_location else None
    tls = {"security.protocol": "SSL"} | ({"ssl.ca.location": ca} if ca else {})
    attempts = {
        # plaintext Kafka protocol to the TLS listener
        "plaintext_9093": try_metadata(base),
        # a plaintext listener on the classic port: none exists
        "plaintext_9092": try_metadata({"bootstrap.servers": f"{host}:9092"}),
        # TLS without a login: the listener wants SCRAM
        "tls_no_sasl_9093": try_metadata(base | tls),
        # TLS + SCRAM with a wrong password
        "tls_wrong_password_9093": try_metadata(
            connection(settings) | {"sasl.password": "wrong-" + uuid.uuid4().hex}
        ),
        # the control: our real login works
        "tls_scram_9093": try_metadata(connection(settings)),
    }
    out(protocol=settings.kafka_security_protocol.value, attempts=attempts)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m cashflow.events.k8s_proof")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare")
    sub.add_parser("change").add_argument("--invoice", type=uuid.UUID, required=True)
    w = sub.add_parser("wait")
    w.add_argument("--event", type=uuid.UUID, required=True)
    w.add_argument("--timeout", type=float, default=180)
    sub.add_parser("duplicate").add_argument("--event", type=uuid.UUID, required=True)
    sub.add_parser("poison").add_argument("--timeout", type=float, default=180)
    sub.add_parser("acl").add_argument("--other-topic", default="cashflow.dispute")
    sub.add_parser("plaintext")
    args = parser.parse_args()
    settings = load_settings()
    if settings.kafka_security_protocol is KafkaSecurityProtocol.PLAINTEXT:
        sys.exit("k8s_proof runs against the Strimzi cluster (KAFKA_SECURITY_PROTOCOL=SASL_SSL)")
    if args.command == "prepare":
        asyncio.run(cmd_prepare(settings))
    elif args.command == "change":
        asyncio.run(cmd_change(settings, args.invoice))
    elif args.command == "wait":
        asyncio.run(cmd_wait(settings, args.event, args.timeout))
    elif args.command == "duplicate":
        asyncio.run(cmd_duplicate(settings, args.event))
    elif args.command == "poison":
        asyncio.run(cmd_poison(settings, args.timeout))
    elif args.command == "acl":
        cmd_acl(settings, args.other_topic)
    else:
        cmd_plaintext(settings)


if __name__ == "__main__":
    main()
