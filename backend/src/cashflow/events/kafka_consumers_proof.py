"""The 5.3 proof on the real stack: Kafka consumers have each effect once, and bad messages
never block a partition.

    make events-up && make debezium-register && make events-consumers-proof

It starts Temporal if it is stopped (the signaller and collections consumers signal it;
stopped again at the end), then runs `python -m cashflow.events.kafka_run` (all three
consumers, one process, `EVENTS_BACKEND=kafka`) as a child process, stopping and restarting
it between steps (Ctrl+Break = the graceful stop). Every domain change is real: a controller
approves a payment proposal and it is applied (as the API does), Debezium publishes the
outbox, the consumers take it from Kafka. The ERP writer's effect is the audit row
`erp.payment_registered` with the event id (the tenant's ERP is the fake corpus ERP, which
forgets between calls: only our inbox stops a repeat).

1. **Duplicate delivery:** a change → its `ar.payment.applied` handled once by each of the
   three consumers → the identical Kafka message published again → all three skip it
   (inbox) → one inbox row per consumer, one ERP registration.
2. **Poison messages:** unreadable JSON (with a tenant header) and a message with no tenant,
   on the same partition as the next change → both in `cashflow.dlq.erp-writer` with the
   `dlq.*` headers; one task for the tenant's message, none for the tenant-less one; the
   change right after them is processed (the partition is not blocked).
3. **Crash:** (a) killed after the Postgres commit, before the offset commit → the offset
   stayed behind → restarted → redelivered → skipped → one registration; (b) killed inside
   the transaction → nothing written → restarted → processed once.
4. **Transient retry:** the ERP "down" for 2 calls → done on attempt 3, nothing in the DLQ.
5. **DLQ replay:** 6 calls time out (an error no breaker claims, 5.5) → retries exhausted → DLQ + task → the ERP
   "fixed" (a clean restart) → `dlq replay` → processed once, audited `events.dlq_replayed`.

Its own tenant (`kafka-consumers-proof`); prints PASS/FAIL per check, timings and memory.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, Consumer, Producer, TopicPartition
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.auth.approvals import Approver, approve
from cashflow.config import Settings, load_settings
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ActorType, ApprovalSubject, InvoiceStatus, Role
from cashflow.events import dlq, kafka
from cashflow.events.kafka_consumers import CRASH_EXIT, Raw, dlq_key, group_id
from cashflow.events.kafka_proof import Proof, connector_running, setup
from cashflow.events.kafka_run import connection, producer_config, to_raw
from cashflow.matching.service import apply_proposal
from cashflow.tenancy.context import tenant_transaction

SLUG = "kafka-consumers-proof"
TOPIC = "cashflow.invoice"
CONSUMERS = ("collections", "erp-writer", "signaller")
TEMPORAL = "cashflow-temporal-1"
BACKEND = Path(__file__).resolve().parents[3]
WAIT_S = 90.0

results: list[tuple[bool, str]] = []
timings: list[tuple[str, float]] = []


def check(ok: bool, what: str) -> bool:
    results.append((ok, what))
    print(f"   {'PASS' if ok else 'FAIL'}  {what}")
    return ok


# ------------------------------------------------------------------ the consumer process
class Consumers:
    """`python -m cashflow.events.kafka_run` as a child; its JSON log lines in a file."""

    def __init__(self, settings: Settings, logdir: Path) -> None:
        self.settings, self.logdir = settings, logdir
        self.proc: subprocess.Popen[bytes] | None = None
        self.log: Path | None = None
        self.runs = 0

    def start(self, fault: dict[str, str] | None = None) -> None:
        self.runs += 1
        self.log = self.logdir / f"consumers-{self.runs}.log"
        env = os.environ | {
            "EVENTS_BACKEND": "kafka",
            "KAFKA_SESSION_TIMEOUT_MS": "10000",  # a killed member frees its partitions fast
            "PYTHONUNBUFFERED": "1",
        }
        for name in ("CASHFLOW_KAFKA_FAULT", "CASHFLOW_KAFKA_FAULT_EVENT"):
            env.pop(name, None)
        env |= fault or {}
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        with self.log.open("wb") as out:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "cashflow.events.kafka_run"],
                cwd=BACKEND,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        began = time.monotonic()
        while len(self.lines("partitions assigned")) < len(CONSUMERS):
            if self.proc.poll() is not None or time.monotonic() - began > WAIT_S:
                sys.exit(f"the consumers did not start; log: {self.log}")
            time.sleep(0.5)

    def lines(self, msg: str, **fields: Any) -> list[dict[str, Any]]:
        if self.log is None or not self.log.exists():
            return []
        out = []
        for line in self.log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("msg") == msg and all(row.get(k) == v for k, v in fields.items()):
                out.append(row)
        return out

    def stop(self) -> None:
        """The graceful stop (Ctrl+Break on Windows, SIGTERM elsewhere)."""
        if self.proc is None or self.proc.poll() is not None:
            return
        sig = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
        self.proc.send_signal(sig)
        try:
            self.proc.wait(30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(10)

    def wait_exit(self, timeout: float = WAIT_S) -> int | None:
        if self.proc is None:
            return None
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def memory_mb(self) -> float | None:
        """Working set of the consumer process. In a uv venv on Windows `python.exe` is a small
        launcher that starts the real interpreter as its child: count both."""
        if self.proc is None or self.proc.poll() is not None or os.name != "nt":
            return None
        pid = self.proc.pid
        script = (
            f"$k = Get-CimInstance Win32_Process -Filter 'ParentProcessId={pid}';"
            f"$s = (Get-Process -Id {pid}).WorkingSet64;"
            "foreach ($c in $k) { $s += $c.WorkingSetSize }; $s"
        )
        out = subprocess.run(  # noqa: S603
            ["powershell", "-NoProfile", "-Command", script],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        try:
            return int(out.splitlines()[-1]) / 1024 / 1024
        except (IndexError, ValueError):
            return None


# ------------------------------------------------------------------ data
async def prepare(sessions: async_sessionmaker[AsyncSession]) -> tuple[Proof, uuid.UUID, str]:
    """The tenant (5.2's setup), a fake corpus ERP connection, and one invoice that is open in
    that ERP (each change pays 1.00 AED on it). Returns (proof, invoice id, its partition key)."""
    p = await setup(sessions, SLUG)
    fake = FakeErpConnector()
    erp = next(
        i
        for i in fake.invoices.values()
        if i.status is InvoiceStatus.OPEN and i.total_amount >= Decimal("1000")
    )
    async with tenant_transaction(sessions, p.tenant_id) as s:
        if not await s.scalar(text("SELECT count(*) FROM connections WHERE kind = 'odoo'")):
            await s.execute(
                text(
                    "INSERT INTO connections (tenant_id, kind, display_name, config) VALUES"
                    " (:t, 'odoo', 'Proof ERP (fake corpus)', CAST(:c AS jsonb))"
                ),
                {"t": p.tenant_id, "c": json.dumps({"url": "fake://corpus", "database": "x"})},
            )
        invoice = await s.scalar(
            text("SELECT id FROM invoices WHERE erp_id = :e"), {"e": erp.erp_id}
        )
        if invoice is None:
            invoice = await s.scalar(
                text(
                    "INSERT INTO invoices (tenant_id, customer_id, erp_id, number, issue_date,"
                    " due_date, total_amount, open_amount) VALUES (:t, :c, :e, :n,"
                    " '2026-10-01', '2026-11-01', :a, :a) RETURNING id"
                ),
                {
                    "t": p.tenant_id,
                    "c": p.customer_id,
                    "e": erp.erp_id,
                    "n": f"KCP-{erp.number}",
                    "a": erp.total_amount,
                },
            )
    return p, invoice, f"{p.tenant_id}:{invoice}"


async def change(p: Proof, invoice_id: uuid.UUID) -> uuid.UUID:
    """One real domain change: a 1.00 AED payment approved and applied. Returns the id of
    its `ar.payment.applied` event."""
    proposal_id = uuid.uuid4()
    async with tenant_transaction(p.sessions, p.tenant_id) as s:
        line_no = await s.scalar(text("SELECT coalesce(max(line_no), 0) + 1 FROM bank_lines"))
        line_id = await s.scalar(
            text(
                "INSERT INTO bank_lines (tenant_id, statement_id, line_no, value_date, amount,"
                " direction, status, unapplied_amount, reference_text) VALUES (:t, :st, :n,"
                " '2026-11-10', 1.00, 'credit', 'review', 1.00, '5.3 proof') RETURNING id"
            ),
            {"t": p.tenant_id, "st": p.statement_id, "n": line_no},
        )
        await s.execute(
            text(
                "INSERT INTO payment_allocations (tenant_id, bank_line_id, invoice_id,"
                " proposal_id, amount, confidence, method, reason, status) VALUES (:t, :l, :i,"
                " :p, 1.00, 0.9, 'ai:llm', '5.3 proof', 'pending_review')"
            ),
            {"t": p.tenant_id, "l": line_id, "i": invoice_id, "p": proposal_id},
        )
    async with tenant_transaction(p.sessions, p.tenant_id) as s:
        who = Approver(user_id=p.controller, tenant_id=p.tenant_id, role=Role.CONTROLLER)
        await approve(s, who, ApprovalSubject.PAYMENT_PROPOSAL, proposal_id)
        await apply_proposal(
            s, p.tenant_id, proposal_id, actor_type=ActorType.USER, actor_id=p.controller
        )
    async with tenant_transaction(p.sessions, p.tenant_id) as s:
        event: uuid.UUID = await s.scalar(
            text(
                "SELECT id FROM outbox WHERE event_type = 'ar.payment.applied'"
                " AND payload->>'bank_line_id' = :l"
            ),
            {"l": str(line_id)},
        )
    return event


class Facts:
    def __init__(self, p: Proof) -> None:
        self.p = p

    async def one(self, sql: str, **params: object) -> Any:
        async with tenant_transaction(self.p.sessions, self.p.tenant_id) as s:
            return await s.scalar(text(sql), params)

    async def inbox(self, event: uuid.UUID, consumer: str | None = None) -> int:
        if consumer is None:
            return int(await self.one("SELECT count(*) FROM inbox WHERE event_id = :e", e=event))
        return int(
            await self.one(
                "SELECT count(*) FROM inbox WHERE event_id = :e AND consumer = :c",
                e=event,
                c=consumer,
            )
        )

    async def registered(self, event: uuid.UUID) -> int:
        return int(
            await self.one(
                "SELECT count(*) FROM audit_log WHERE action = 'erp.payment_registered'"
                " AND details->>'event_id' = :e",
                e=str(event),
            )
        )

    async def latency_ms(self, event: uuid.UUID, consumer: str = "erp-writer") -> int:
        """The inbox row's time minus the outbox row's: commit → handled, through Kafka."""
        return int(
            await self.one(
                "SELECT (extract(epoch FROM i.processed_at - o.occurred_at) * 1000)::int"
                " FROM inbox i JOIN outbox o ON o.id = i.event_id"
                " WHERE i.event_id = :e AND i.consumer = :c",
                e=event,
                c=consumer,
            )
            or -1
        )

    async def tasks(self, key: str) -> list[Any]:
        async with tenant_transaction(self.p.sessions, self.p.tenant_id) as s:
            rows = await s.execute(
                text("SELECT id, details FROM ar_tasks WHERE details->>'dlq_key' = :k"), {"k": key}
            )
            return list(rows.all())


async def until(what: Callable[[], Any], timeout: float = WAIT_S) -> float:
    """Poll `what` (sync or async) until truthy; returns seconds taken (-1: timed out)."""
    began = time.monotonic()
    while time.monotonic() - began < timeout:
        got = what()
        if asyncio.iscoroutine(got):
            got = await got
        if got:
            return time.monotonic() - began
        await asyncio.sleep(0.5)
    return -1.0


# ------------------------------------------------------------------ Kafka helpers
def find(settings: Settings, topic: str, event_id: uuid.UUID) -> Raw | None:
    """The message carrying `event_id` (header `id`), read from the beginning, no group."""
    reader = Consumer(
        connection(settings)
        | {
            "group.id": "cashflow.tools.proof",
            "enable.auto.commit": False,
        }
    )
    try:
        parts = reader.list_topics(topic, timeout=10).topics[topic].partitions
        ends = {
            p: reader.get_watermark_offsets(TopicPartition(topic, p), timeout=10)[1] for p in parts
        }
        reader.assign([TopicPartition(topic, p, OFFSET_BEGINNING) for p in parts])
        done = {p for p, end in ends.items() if end == 0}
        found = None
        while len(done) < len(parts):
            msg = reader.poll(5)
            if msg is None:
                break
            if msg.error():
                continue
            r = to_raw(msg)
            if dict(r.headers).get("id") == str(event_id).encode():
                found = r
            if r.offset >= ends[r.partition] - 1:
                done.add(r.partition)
        return found
    finally:
        reader.close()


def committed(settings: Settings, consumer: str, partition: int) -> int:
    """The group's committed offset on `TOPIC`[partition] (-1001 = none), without joining."""
    c = Consumer(connection(settings) | {"group.id": group_id(consumer)})
    try:
        [tp] = c.committed([TopicPartition(TOPIC, partition)], timeout=10)
        return int(tp.offset)
    finally:
        c.close()


def publish(
    settings: Settings, key: bytes | None, value: bytes | None, headers: list[tuple[str, bytes]]
) -> tuple[int, int]:
    producer = Producer(producer_config(settings))
    at: dict[str, tuple[int, int]] = {}

    def delivered(err: Any, msg: Any) -> None:
        if err is None:
            at["x"] = (int(msg.partition()), int(msg.offset()))

    sent: list[tuple[str, str | bytes | None]] = list(headers)
    producer.produce(TOPIC, key=key, value=value, headers=sent, on_delivery=delivered)
    producer.flush(15)
    if "x" not in at:
        sys.exit("the proof could not publish to Kafka")
    return at["x"]


def dlq_offsets(settings: Settings, consumer: str = "erp-writer") -> list[int]:
    return [d.offset for d in dlq.read_dlq(settings, consumer)]


def temporal_running() -> bool:
    out = subprocess.run(  # noqa: S603
        ["docker", "inspect", "-f", "{{.State.Running}}", TEMPORAL],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() == "true"


def compose(*args: str) -> None:
    """`docker compose` on the core profile (Temporal may never have been created)."""
    subprocess.run(  # noqa: S603  (fixed program, our arguments)
        [  # noqa: S607
            "docker",
            "compose",
            "--env-file",
            ".env",
            "-f",
            "deploy/compose/docker-compose.yml",
            "--profile",
            "core",
            *args,
        ],
        cwd=BACKEND.parent,
        capture_output=True,
        check=True,
    )


def docker_stats() -> str:
    return subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


# ------------------------------------------------------------------ the steps
async def step1(c: Consumers, f: Facts, p: Proof, invoice: uuid.UUID, settings: Settings) -> None:
    print("1. duplicate delivery")
    began = time.monotonic()
    event = await change(p, invoice)
    took = await until(lambda: f.inbox(event))
    await until(lambda: _all_three(f, event))
    print(
        f"   change {event}: handled {took:.1f} s after the commit was made"
        f" (commit -> inbox {await f.latency_ms(event)} ms, through Debezium + Kafka)"
    )
    check(await _all_three(f, event), "each consumer handled it once (one inbox row each)")
    check(await f.registered(event) == 1, "the ERP writer registered the payment once")
    stats = docker_stats()
    memory = c.memory_mb()
    message = find(settings, TOPIC, event)
    if message is None:
        check(False, "the event's message found on cashflow.invoice")
        return
    at = publish(settings, message.key, message.value, list(message.headers))
    print(
        f"   the identical message published again: {TOPIC}[{at[0]}]@{at[1]}"
        f" (first copy @{message.offset})"
    )
    check(
        at[0] == message.partition,
        f"same key, same partition as Debezium's copy ({at[0]}): our producers hash like Java",
    )
    await until(lambda: len(_dupes(c, event)) == len(CONSUMERS))
    check(
        sorted(r["consumer"] for r in _dupes(c, event)) == list(CONSUMERS),
        "all three consumers got the copy and skipped it (outcome=duplicate)",
    )
    check(
        await f.inbox(event) == 3 and await f.registered(event) == 1,
        "still one inbox row per consumer and ONE ERP registration",
    )
    timings.append(("1 duplicate delivery", time.monotonic() - began))
    print("   docker stats --no-stream (everything running):")
    for line in stats.splitlines():
        print(f"      {line}")
    print(f"   the consumers' Python process (3 groups): {memory or 0:.0f} MB working set")


def _dupes(c: Consumers, event: uuid.UUID) -> list[dict[str, Any]]:
    return c.lines("kafka message handled", event=str(event), outcome="duplicate")


async def _all_three(f: Facts, event: uuid.UUID) -> bool:
    return all([await f.inbox(event, name) == 1 for name in CONSUMERS])


async def step2(
    c: Consumers, f: Facts, p: Proof, invoice: uuid.UUID, key: str, settings: Settings
) -> None:
    print("2. poison messages")
    began = time.monotonic()
    before = dlq_offsets(settings)
    tenant = (("tenant_id", str(p.tenant_id).encode()),)
    bad_json = publish(
        settings, key.encode(), b'{"event_type": "ar.payment.applied", oops', list(tenant)
    )
    no_tenant = publish(
        settings,
        key.encode(),
        json.dumps({"event_type": "ar.payment.applied", "schema_version": 1}).encode(),
        [("event_type", b"ar.payment.applied")],
    )
    event = await change(p, invoice)
    print(
        f"   published: unreadable JSON @{bad_json[1]}, no tenant @{no_tenant[1]} on"
        f" {TOPIC}[{bad_json[0]}]; then a real change {event}"
    )
    took = await until(lambda: f.registered(event))
    message = find(settings, TOPIC, event)
    same = message is not None and message.partition == bad_json[0] == no_tenant[0]
    check(
        took >= 0 and same and message is not None and message.offset > no_tenant[1],
        f"the change after them on the same partition was processed ({took:.1f} s): not blocked",
    )
    await until(lambda: len(dlq_offsets(settings)) >= len(before) + 2)
    letters = [d for d in dlq.read_dlq(settings, "erp-writer") if d.offset not in before]
    by_offset = {int(d.headers["dlq.original.offset"]): d for d in letters}
    first, second = by_offset.get(bad_json[1]), by_offset.get(no_tenant[1])
    check(
        first is not None
        and first.headers["dlq.error.kind"] == "bad_json"
        and first.headers["dlq.original.topic"] == TOPIC
        and first.headers["dlq.original.partition"] == str(bad_json[0])
        and first.headers["dlq.attempts"] == "1"
        and first.raw.value == b'{"event_type": "ar.payment.applied", oops',
        "unreadable JSON -> cashflow.dlq.erp-writer, original bytes + dlq.* headers",
    )
    check(
        second is not None and second.headers["dlq.error.kind"] == "missing_tenant",
        "no tenant header -> cashflow.dlq.erp-writer (missing_tenant)",
    )
    if first:
        print("   make dlq-list CONSUMER=erp-writer shows:")
        for line in dlq.show(first).splitlines():
            print(f"      {line}")
    poison_key = f"{TOPIC}:{bad_json[0]}:{bad_json[1]}"
    await until(lambda: _task_has_all(f, poison_key))
    tasks = await f.tasks(poison_key)
    check(
        len(tasks) == 1 and sorted(tasks[0][1]["consumers"]) == list(CONSUMERS),
        f"ONE task for the tenant's bad message (dead-lettered by all 3 consumers: {tasks[0][1]['consumers'] if tasks else '-'})",
    )
    check(
        await f.tasks(f"{TOPIC}:{no_tenant[0]}:{no_tenant[1]}") == [],
        "no task for the tenant-less one (no tenant to give it to: the DLQ + error log)",
    )
    timings.append(("2 poison messages", time.monotonic() - began))
    del c


async def _task_has_all(f: Facts, key: str) -> bool:
    tasks = await f.tasks(key)
    return bool(tasks) and len(tasks[0][1].get("consumers", [])) == len(CONSUMERS)


async def step3(c: Consumers, f: Facts, p: Proof, invoice: uuid.UUID, settings: Settings) -> None:
    print("3a. crash after the Postgres commit, before the offset commit")
    began = time.monotonic()
    c.stop()
    event = await change(p, invoice)
    await asyncio.sleep(2)  # Debezium has it on Kafka before the consumers come back
    c.start({"CASHFLOW_KAFKA_FAULT": "crash_after_db", "CASHFLOW_KAFKA_FAULT_EVENT": str(event)})
    code = c.wait_exit()
    message = find(settings, TOPIC, event)
    if message is None:
        sys.exit(f"the event {event} is not on {TOPIC}")
    offset = committed(settings, "erp-writer", message.partition)
    check(code == CRASH_EXIT, f"the process died at the injected point (exit {code})")
    check(
        await f.inbox(event, "erp-writer") == 1 and await f.registered(event) == 1,
        "the Postgres commit happened (inbox row + ERP registration)",
    )
    check(
        offset <= message.offset,
        f"the Kafka offset did not move past it (committed {offset}, message @{message.offset})",
    )
    restart = time.monotonic()
    c.start()
    took = await until(
        lambda: c.lines(
            "kafka message handled", event=str(event), consumer="erp-writer", outcome="duplicate"
        )
    )
    check(
        took >= 0 and await f.registered(event) == 1 and await f.inbox(event, "erp-writer") == 1,
        f"restarted -> redelivered -> skipped by the inbox -> still ONE registration"
        f" ({time.monotonic() - restart:.1f} s after the restart)",
    )
    timings.append(("3a crash after the Postgres commit", time.monotonic() - began))

    print("3b. crash inside the transaction, before the Postgres commit")
    began = time.monotonic()
    c.stop()
    event = await change(p, invoice)
    await asyncio.sleep(2)
    c.start({"CASHFLOW_KAFKA_FAULT": "crash_before_db", "CASHFLOW_KAFKA_FAULT_EVENT": str(event)})
    code = c.wait_exit()
    check(code == CRASH_EXIT, f"the process died at the injected point (exit {code})")
    check(
        await f.inbox(event, "erp-writer") == 0 and await f.registered(event) == 0,
        "nothing was written (the transaction rolled back with the process)",
    )
    c.start()
    took = await until(lambda: f.registered(event))
    check(
        took >= 0 and await f.registered(event) == 1 and await f.inbox(event, "erp-writer") == 1,
        f"restarted -> redelivered -> processed ONCE ({took:.1f} s)",
    )
    timings.append(("3b crash before the Postgres commit", time.monotonic() - began))


async def step4(c: Consumers, f: Facts, p: Proof, invoice: uuid.UUID, settings: Settings) -> None:
    print("4. transient errors: the ERP down for 2 calls")
    began = time.monotonic()
    c.stop()
    c.start({"CASHFLOW_KAFKA_FAULT": "transient:2"})
    before = dlq_offsets(settings)
    event = await change(p, invoice)
    await until(lambda: f.registered(event))
    retries = c.lines("kafka message failed: retrying in place", event=str(event))
    handled = c.lines("kafka message handled", event=str(event), consumer="erp-writer")
    waits = [r.get("wait_s") for r in retries]
    print(f"   retries: {[(r['attempt'], r['error']) for r in retries]}, waits {waits} s")
    check(
        [r["attempt"] for r in retries] == [1, 2]
        and [(h["attempt"], h["outcome"]) for h in handled] == [(3, "done")],
        "processed on attempt 3 after 2 waits (1 s and 2 s steps, jittered)",
    )
    check(
        await f.registered(event) == 1 and dlq_offsets(settings) == before,
        "one ERP registration, nothing in the DLQ",
    )
    timings.append(("4 transient retry", time.monotonic() - began))


async def step5(c: Consumers, f: Facts, p: Proof, invoice: uuid.UUID, settings: Settings) -> None:
    print("5. retries exhausted -> DLQ -> fixed -> replay")
    began = time.monotonic()
    c.stop()
    # 5.5: an ERP outage now pauses the consumer (no DLQ); errors no breaker claims keep the
    # retries-then-DLQ road this step proves.
    c.start({"CASHFLOW_KAFKA_FAULT": "unattributed:6"})
    before = dlq_offsets(settings)
    event = await change(p, invoice)
    await until(lambda: len(dlq_offsets(settings)) > len(before), timeout=WAIT_S)
    new = [d for d in dlq.read_dlq(settings, "erp-writer") if d.offset not in before]
    letter = next((d for d in new if d.headers.get("id") == str(event)), None)
    check(
        letter is not None
        and letter.headers["dlq.attempts"] == "6"
        and letter.headers["dlq.error.class"] == "TimeoutError",
        f"after 6 attempts (~{time.monotonic() - began:.0f} s) -> cashflow.dlq.erp-writer"
        f" @{letter.offset if letter else '?'}",
    )
    check(await f.registered(event) == 0, "not registered (the ERP never answered)")
    tasks = await f.tasks(dlq_key(_orig(letter))) if letter else []
    check(len(tasks) == 1, "one task tells a person")
    c.stop()
    c.start()  # "the ERP is fixed": no fault
    if letter is None:
        return
    done = subprocess.run(  # noqa: S603  (the replay tool, as `make dlq-replay` runs it)
        [sys.executable, "-m", "cashflow.events.dlq", "replay", "erp-writer", str(letter.offset)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    print("   make dlq-replay CONSUMER=erp-writer OFFSET=" + str(letter.offset))
    for line in done.stdout.strip().splitlines():
        print(f"      {line}")
    replayed_to = f"replayed to {TOPIC}[{_orig(letter).partition}]"
    check(
        replayed_to in done.stdout,
        f"replayed to the original partition ({_orig(letter).partition}): the item's order holds",
    )
    took = await until(lambda: f.registered(event))
    replays = await f.one(
        "SELECT count(*) FROM audit_log WHERE action = 'events.dlq_replayed' AND subject_id = :e",
        e=event,
    )
    await until(lambda: len(_dupes(c, event)) >= 2)
    check(
        took >= 0 and await f.registered(event) == 1 and replays == 1,
        f"replayed -> processed once ({took:.1f} s), audited events.dlq_replayed",
    )
    check(
        sorted(r["consumer"] for r in _dupes(c, event)) == ["collections", "signaller"],
        "the other two consumers had it already: the replay was a duplicate for them",
    )
    timings.append(("5 DLQ + replay", time.monotonic() - began))


def _orig(letter: dlq.DeadLetter) -> Raw:
    topic, partition, offset = letter.original()
    return Raw(topic, partition, offset, None, None)


async def main() -> None:
    settings = load_settings()
    name = kafka.load_connector()["name"]
    if not connector_running(settings, name):
        sys.exit("the connector isn't RUNNING: make events-up, then make debezium-register")
    started_temporal = not temporal_running()
    if started_temporal:
        print("0. starting Temporal for the signaller and collections consumers")
        compose("up", "-d", "--wait", "temporal")
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    started = time.monotonic()
    logdir = Path(tempfile.mkdtemp(prefix="cashflow-5.3-"))
    consumers = Consumers(settings, logdir)
    try:
        p, invoice, key = await prepare(sessions)
        print(f"0. proof tenant {SLUG} ({p.tenant_id}); connector {name} RUNNING; logs {logdir}")
        f = Facts(p)
        boot = time.monotonic()
        consumers.start()
        print(f"   consumers up and assigned in {time.monotonic() - boot:.1f} s")
        await step1(consumers, f, p, invoice, settings)
        await step2(consumers, f, p, invoice, key, settings)
        await step3(consumers, f, p, invoice, settings)
        await step4(consumers, f, p, invoice, settings)
        await step5(consumers, f, p, invoice, settings)
    finally:
        consumers.stop()
        await engine.dispose()
        if started_temporal:
            compose("stop", "temporal")
            print("   Temporal stopped again (the proof started it)")

    print("\ntimings:")
    for what, seconds in timings:
        print(f"   {what:<38} {seconds:6.1f} s")
    failed = [w for ok, w in results if not ok]
    print(
        f"\n{len(results) - len(failed)}/{len(results)} checks passed in "
        f"{time.monotonic() - started:.0f} s"
    )
    print("PROOF OK" if not failed else "PROOF FAILED")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
