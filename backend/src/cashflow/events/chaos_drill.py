"""The 5.5 chaos drill: break the Kafka road on purpose, with traffic flowing, and measure.

    make events-up && make debezium-register
    make chaos-drill                         # every scenario, in order
    make chaos-drill SCENARIO=erp            # one: broker | poison | crash | erp | connect | backfill

Every event is a real domain change made through the app's code (a controller approves a
1.00 AED payment and it is applied, as the API does) → outbox → WAL → Debezium → Kafka → the three
consumers (`python -m cashflow.events.kafka_run`, one child process, `EVENTS_BACKEND=kafka`).
The ERP writer's effect is the audit row `erp.payment_registered` with the event id (the
tenant's ERP is the fake corpus ERP, which keeps nothing between calls: only our inbox stops a
second registration). Its own tenant: `chaos-drill`, six invoices (so traffic spreads over the
partitions).

Scenarios (each prints PASS/FAIL checks, measurements and a timeline in UTC):
1. **broker**: the broker killed (SIGKILL) for 60 s while 50 changes are made → no loss, no
   doubles; peaks of consumer lag, backlog (committed in Postgres, not yet handled) and WAL
   held by the slot; time to drain after the broker is back.
2. **poison**: 40 changes with 5 poison messages (3 unreadable, 2 that break their schema)
   on the busiest partition → DLQ + one task each; the partition keeps flowing.
3. **crash**: a burst of 100 changes; the consumer process killed (TerminateProcess /
   SIGKILL, the whole tree) mid-burst → restarted → 100 effects, 0 doubles.
4. **erp**: the ERP down for 2 minutes (`CASHFLOW_KAFKA_FAULT=erp_down_file:…`: every call
   fails as a 5xx would) while changes keep coming → how many dead-letter; then a replay.
5. **connect**: Kafka Connect stopped for 20 s and started, its slot intact → resumes from
   the slot, no loss, no doubles (copies on the topic counted: Debezium is at-least-once).
6. **backfill**: the slot dropped (as if `lost`), 10 changes made with no slot, Connect
   re-pointed (KIP-875 offsets reset) → those 10 never reach Kafka → `make outbox-backfill` →
   processed once; backfilled again → all duplicates.

Honest limits: one broker on a laptop (RF 1), synthetic traffic of tens of events, the ERP
outage injected at the connector boundary (not a real Odoo going down).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from confluent_kafka import OFFSET_BEGINNING, Consumer, KafkaException, TopicPartition
from confluent_kafka.admin import AdminClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.config import Settings, load_settings
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import InvoiceStatus
from cashflow.events import contracts, dlq, kafka
from cashflow.events.backfill import backfill
from cashflow.events.kafka_consumers_proof import (
    BACKEND,
    CONSUMERS,
    Consumers,
    change,
    compose,
    docker_stats,
    publish,
    temporal_running,
)
from cashflow.events.kafka_proof import Proof, connector_running, psql, setup, slot
from cashflow.events.kafka_run import connection, to_raw
from cashflow.tenancy.context import tenant_transaction

SLUG = "chaos-drill"
TOPIC = "cashflow.invoice"
KAFKA_CONTAINER = "cashflow-kafka-1"
CONNECT_CONTAINER = "cashflow-connect-1"
INVOICES = 6
SAMPLE_S = 2.0
RECOVER_S = 120.0  # how long the road may take to recover by itself after a broker outage
SCENARIOS = ("broker", "poison", "crash", "erp", "connect", "backfill")

results: list[tuple[str, bool, str]] = []
timeline: list[tuple[str, str, str]] = []
measures: dict[str, dict[str, Any]] = {}


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def stamp(scenario: str, what: str) -> None:
    t = now().isoformat(timespec="seconds").replace("+00:00", "Z")
    timeline.append((t, scenario, what))
    print(f"   [{t}] {what}")


def check(scenario: str, ok: bool, what: str) -> bool:
    results.append((scenario, ok, what))
    print(f"   {'PASS' if ok else 'FAIL'}  {what}")
    return ok


def measure(scenario: str, **values: Any) -> None:
    measures.setdefault(scenario, {}).update(values)
    for k, v in values.items():
        print(f"   measure  {k} = {v}")


def docker(*args: str, check_: bool = True) -> str:
    done = subprocess.run(  # noqa: S603  (fixed program, our arguments)
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if check_ and done.returncode != 0:
        sys.exit(f"docker {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def mb(n: int | None) -> str:
    return "n/a" if n is None else f"{n / 1024 / 1024:.2f} MB"


# ------------------------------------------------------------------ watching
@dataclass
class Sample:
    at: float  # seconds since the scenario's start
    backlog: int  # payments committed in Postgres that the erp-writer hasn't handled
    lag: int | None  # the erp-writer group's lag on cashflow.invoice (None: broker down)
    retained: int | None  # WAL bytes the slot holds (restart_lsn behind the server)
    active: str | None  # the slot's `active`


class LagProbe:
    """A group's lag without joining it: committed offsets vs the high watermarks."""

    def __init__(self, settings: Settings, consumer: str = "erp-writer") -> None:
        self.c = Consumer(
            connection(settings) | {"group.id": f"cashflow.{consumer}", "enable.auto.commit": False}
        )

    def lag(self) -> int | None:
        try:
            parts = self.c.list_topics(TOPIC, timeout=3).topics[TOPIC].partitions
            tps = [TopicPartition(TOPIC, p) for p in parts]
            total = 0
            for tp in self.c.committed(tps, timeout=3):
                low, high = self.c.get_watermark_offsets(
                    TopicPartition(TOPIC, tp.partition), timeout=3
                )
                total += high - (tp.offset if tp.offset >= 0 else low)
            return total
        except (KafkaException, KeyError):
            return None

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.c.close()


@dataclass
class Watch:
    drill: Drill
    since: dt.datetime
    samples: list[Sample] = field(default_factory=list)

    async def run(self, stop: asyncio.Event) -> None:
        probe = LagProbe(self.drill.settings)
        began = time.monotonic()
        try:
            while not stop.is_set():
                backlog = await self.drill.backlog(self.since)
                lag = await asyncio.to_thread(probe.lag)
                s = await asyncio.to_thread(slot)
                self.samples.append(
                    Sample(
                        round(time.monotonic() - began, 1),
                        backlog,
                        lag,
                        int(s["retained"]) if s else None,
                        s.get("active") if s else None,
                    )
                )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), SAMPLE_S)
        finally:
            probe.close()

    def peak(self, name: str) -> int | None:
        values = [getattr(s, name) for s in self.samples if getattr(s, name) is not None]
        return max(values) if values else None

    def series(self) -> str:
        """A compact line: t:backlog/lag every ~10 s, for the proof file."""
        out, last = [], -10.0
        for s in self.samples:
            if s.at - last >= 10:
                out.append(f"{s.at:.0f}s:{s.backlog}/{'-' if s.lag is None else s.lag}")
                last = s.at
        return " ".join(out)


# ------------------------------------------------------------------ the drill's world
class Drill:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.settings, self.sessions = settings, sessions
        self.logdir = Path(tempfile.mkdtemp(prefix="cashflow-5.5-"))
        self.consumers = Consumers(settings, self.logdir)
        self.p: Proof
        self.invoices: list[uuid.UUID] = []

    async def prepare(self) -> None:
        """The tenant (5.2's setup), a fake corpus ERP connection, six invoices open in it."""
        self.p = await setup(self.sessions, SLUG)
        fake = FakeErpConnector()
        open_ = [
            i
            for i in fake.invoices.values()
            if i.status is InvoiceStatus.OPEN and i.total_amount >= Decimal("1000")
        ][:INVOICES]
        async with tenant_transaction(self.sessions, self.p.tenant_id) as s:
            if not await s.scalar(text("SELECT count(*) FROM connections WHERE kind = 'odoo'")):
                await s.execute(
                    text(
                        "INSERT INTO connections (tenant_id, kind, display_name, config) VALUES"
                        " (:t, 'odoo', 'Chaos ERP (fake corpus)', CAST(:c AS jsonb))"
                    ),
                    {
                        "t": self.p.tenant_id,
                        "c": json.dumps({"url": "fake://corpus", "database": "x"}),
                    },
                )
            for erp in open_:
                found = await s.scalar(
                    text("SELECT id FROM invoices WHERE erp_id = :e"), {"e": erp.erp_id}
                )
                if found is None:
                    found = await s.scalar(
                        text(
                            "INSERT INTO invoices (tenant_id, customer_id, erp_id, number,"
                            " issue_date, due_date, total_amount, open_amount) VALUES (:t, :c,"
                            " :e, :n, '2026-10-01', '2026-11-01', :a, :a) RETURNING id"
                        ),
                        {
                            "t": self.p.tenant_id,
                            "c": self.p.customer_id,
                            "e": erp.erp_id,
                            "n": f"CHAOS-{erp.number}",
                            "a": erp.total_amount,
                        },
                    )
                self.invoices.append(found)

    def key(self, invoice: uuid.UUID) -> str:
        return f"{self.p.tenant_id}:{invoice}"

    async def one(self, sql: str, **params: Any) -> Any:
        async with tenant_transaction(self.sessions, self.p.tenant_id) as s:
            return await s.scalar(text(sql), params)

    async def traffic(
        self,
        n: int,
        interval_s: float,
        out: list[uuid.UUID],
        invoices: list[uuid.UUID] | None = None,
    ) -> list[uuid.UUID]:
        """`n` real changes, round robin over the invoices, `interval_s` apart. Appends each
        event id to `out` as it is made (so a watcher sees them during the run)."""
        targets = invoices or self.invoices
        for i in range(n):
            out.append(await change(self.p, targets[i % len(targets)]))
            if interval_s:
                await asyncio.sleep(interval_s)
        return out

    async def backlog(self, since: dt.datetime) -> int:
        return int(
            await self.one(
                "SELECT count(*) FROM outbox o WHERE o.event_type = 'ar.payment.applied'"
                " AND o.occurred_at >= :t AND NOT EXISTS (SELECT 1 FROM inbox i"
                " WHERE i.event_id = o.id AND i.consumer = 'erp-writer')",
                t=since,
            )
        )

    async def inbox(self, events: list[uuid.UUID]) -> dict[str, int]:
        async with tenant_transaction(self.sessions, self.p.tenant_id) as s:
            rows = await s.execute(
                text(
                    "SELECT consumer, count(*) FROM inbox WHERE event_id = ANY(:e)"
                    " GROUP BY consumer"
                ),
                {"e": events},
            )
            return {r[0]: int(r[1]) for r in rows.all()}

    async def registrations(self, events: list[uuid.UUID]) -> tuple[int, int]:
        """(ERP registrations, distinct events registered) for these events."""
        async with tenant_transaction(self.sessions, self.p.tenant_id) as s:
            row = (
                await s.execute(
                    text(
                        "SELECT count(*), count(DISTINCT details->>'event_id') FROM audit_log"
                        " WHERE action = 'erp.payment_registered'"
                        " AND details->>'event_id' = ANY(:e)"
                    ),
                    {"e": [str(e) for e in events]},
                )
            ).one()
            return int(row[0]), int(row[1])

    async def tasks_for(self, events: list[uuid.UUID]) -> int:
        return int(
            await self.one(
                "SELECT count(*) FROM ar_tasks WHERE kind = 'manual_action'"
                " AND details->>'event_id' = ANY(:e)",
                e=[str(e) for e in events],
            )
        )

    async def all_handled(self, events: list[uuid.UUID]) -> bool:
        counts = await self.inbox(events)
        return all(counts.get(c, 0) == len(events) for c in CONSUMERS)

    def dlq_ids(self, consumer: str = "erp-writer") -> dict[str, int]:
        """event id → its DLQ offset (the last one) in cashflow.dlq.<consumer>."""
        return {d.headers.get("id", ""): d.offset for d in dlq.read_dlq(self.settings, consumer)}

    def copies(self, events: list[uuid.UUID]) -> Counter[str]:
        """How many messages on the topic carry each event id (Debezium is at-least-once)."""
        wanted = {str(e) for e in events}
        reader = Consumer(
            connection(self.settings)
            | {"group.id": "cashflow.tools.chaos", "enable.auto.commit": False}
        )
        found: Counter[str] = Counter()
        try:
            parts = reader.list_topics(TOPIC, timeout=10).topics[TOPIC].partitions
            ends = {
                p: reader.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=10)[1]
                for p in parts
            }
            reader.assign([TopicPartition(TOPIC, p, OFFSET_BEGINNING) for p in parts])
            done = {p for p, end in ends.items() if end == 0}
            while len(done) < len(parts):
                msg = reader.poll(5)
                if msg is None:
                    break
                if msg.error():
                    continue
                raw = to_raw(msg)
                ident = (dict(raw.headers).get("id") or b"").decode()
                if ident in wanted:
                    found[ident] += 1
                if raw.offset >= ends[raw.partition] - 1:
                    done.add(raw.partition)
        finally:
            reader.close()
        return found

    def kill_consumers(self) -> None:
        """kill -9 for the whole tree (on Windows the venv's python.exe is a launcher whose
        child is the real interpreter: TerminateProcess on both, no cleanup, no commit)."""
        proc = self.consumers.proc
        if proc is None:
            return
        if os.name == "nt":
            subprocess.run(  # noqa: S603
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],  # noqa: S607
                capture_output=True,
                check=False,
            )
        else:
            proc.kill()
        proc.wait(30)

    def lines(self, msg: str, **fields: Any) -> list[dict[str, Any]]:
        return self.consumers.lines(msg, **fields)


async def until(what: Callable[[], Awaitable[bool] | bool], timeout: float) -> float:
    began = time.monotonic()
    while time.monotonic() - began < timeout:
        got = what()
        if asyncio.iscoroutine(got):
            got = await got
        if got:
            return time.monotonic() - began
        await asyncio.sleep(0.5)
    return -1.0


def broker_up(settings: Settings) -> bool:
    try:
        AdminClient(connection(settings)).list_topics(timeout=3)
    except KafkaException:
        return False
    return True


def connector_state(settings: Settings) -> str:
    st = kafka.status(settings, kafka.load_connector()["name"])
    if not st:
        return "unreachable"
    tasks = ",".join(t.get("state", "?") for t in st.get("tasks", []))
    return f"{st.get('connector', {}).get('state')}/{tasks or 'no task'}"


async def watched(
    d: Drill, body: Callable[[Watch], Awaitable[None]], since: dt.datetime | None = None
) -> Watch:
    w = Watch(d, since or now())
    stop = asyncio.Event()
    sampler = asyncio.create_task(w.run(stop))
    try:
        await body(w)
    finally:
        stop.set()
        await sampler
    return w


# ------------------------------------------------------------------ 1. broker down
async def broker(d: Drill) -> None:
    sc = "broker"
    print("\n1. broker down 60 s during traffic (50 changes)")
    events: list[uuid.UUID] = []
    t: dict[str, float] = {}

    async def body(w: Watch) -> None:
        stamp(sc, "traffic starts: 50 changes, one every 0.6 s")
        made = asyncio.create_task(d.traffic(50, 0.6, events))
        await asyncio.sleep(8)
        docker("kill", KAFKA_CONTAINER)
        t["down"] = time.monotonic()
        stamp(sc, f"broker killed (SIGKILL) after {len(events)} changes")
        await asyncio.sleep(60)
        docker("start", KAFKA_CONTAINER)
        t["up"] = time.monotonic()
        stamp(sc, f"broker started again ({len(events)} changes made so far)")
        await until(lambda: broker_up(d.settings), 90)
        stamp(sc, f"broker answers ({time.monotonic() - t['up']:.1f} s after the start)")
        await made
        stamp(sc, "traffic done: 50 changes")
        took = await until(lambda: d.all_handled(events), RECOVER_S)
        state, active = connector_state(d.settings), (slot() or {}).get("active")
        t["by_itself"] = 1.0 if took >= 0 else 0.0
        if took < 0:  # the first drill run found this: Connect doesn't come back by itself
            backlog = await d.backlog(w.since)
            stamp(
                sc,
                f"STUCK {RECOVER_S:.0f} s after the broker's return: connector/task {state},"
                f" slot active={active}, backlog {backlog}",
            )
            docker("restart", CONNECT_CONTAINER)
            t["restarted"] = time.monotonic()
            stamp(sc, "RECOVERY: docker restart cashflow-connect-1 (runbook section 12)")
            name = kafka.load_connector()["name"]
            await until(lambda: connector_running(d.settings, name), 180)
            stamp(
                sc,
                f"connector RUNNING ({time.monotonic() - t['restarted']:.1f} s after the restart)",
            )
            took = await until(lambda: d.all_handled(events), 300)
        t["drained"] = time.monotonic()
        stamp(sc, f"all 50 handled by the 3 consumers ({took:.1f} s after the last wait began)")

    w = await watched(d, body)
    state = connector_state(d.settings)
    inbox = await d.inbox(events)
    regs, distinct = await d.registrations(events)
    copies = d.copies(events)
    check(
        sc,
        all(inbox.get(c) == 50 for c in CONSUMERS),
        f"no loss: every consumer handled all 50 ({inbox})",
    )
    check(sc, regs == distinct == 50, f"no doubles: 50 ERP registrations for 50 events ({regs})")
    check(
        sc,
        t["by_itself"] == 1.0,
        f"the road recovered by itself within {RECOVER_S:.0f} s of the broker's return"
        + ("" if t["by_itself"] else " (it needed a Connect restart)"),
    )
    check(sc, state == "RUNNING/RUNNING", f"Debezium RUNNING at the end (connector/task {state})")
    measure(
        sc,
        backlog_peak=w.peak("backlog"),
        lag_peak_while_broker_up=w.peak("lag"),
        wal_held_peak=mb(w.peak("retained")),
        drain_s_after_broker_back=round(t["drained"] - t["up"], 1),
        kafka_copies_max=max(copies.values(), default=0),
        events_with_2plus_copies=sum(1 for n in copies.values() if n > 1),
        series_t_backlog_lag=w.series(),
    )


# ------------------------------------------------------------------ 2. poison under load
def poison_envelope(d: Drill, payload: dict[str, Any]) -> tuple[bytes, list[tuple[str, bytes]]]:
    """A well-formed message whose payload breaks its schema (5.4)."""
    event = uuid.uuid4()
    invoice = d.invoices[0]
    env = {
        "event_id": str(event),
        "event_type": "ar.payment.applied",
        "schema_version": 1,
        "tenant_id": str(d.p.tenant_id),
        "occurred_at": now().isoformat(),
        "partition_key": d.key(invoice),
        "aggregate_type": "invoice",
        "aggregate_id": str(invoice),
        "payload": payload,
    }
    headers = [
        ("id", str(event).encode()),
        ("tenant_id", str(d.p.tenant_id).encode()),
        ("event_type", b"ar.payment.applied"),
        ("schema_version", b"1"),
    ]
    return json.dumps(env).encode(), headers


async def poison(d: Drill) -> None:
    sc = "poison"
    print("\n2. poison messages under load (40 changes + 5 poison on one partition)")
    events: list[uuid.UUID] = []
    before = {c: len(dlq.read_dlq(d.settings, c)) for c in CONSUMERS}
    poisoned: list[tuple[int, int]] = []
    example = dict(contracts.schema("ar.payment.applied")["examples"][0])
    bad_payloads = [
        example | {"amount": 1.0},
        {k: v for k, v in example.items() if k != "invoice_id"},
    ]

    async def body(w: Watch) -> None:
        stamp(sc, "traffic starts: 40 changes, one every 0.25 s; 5 poison messages among them")
        made = asyncio.create_task(d.traffic(40, 0.25, events))
        tenant = [("tenant_id", str(d.p.tenant_id).encode())]
        key = d.key(d.invoices[0]).encode()
        for i in range(5):
            await asyncio.sleep(1.5)
            if i < 3:
                value, headers = b'{"event_type": "ar.payment.applied", oops', tenant
            else:
                value, headers = poison_envelope(d, bad_payloads[i - 3])
            poisoned.append(await asyncio.to_thread(publish, d.settings, key, value, list(headers)))
        stamp(
            sc,
            f"5 poison messages published on {TOPIC}[{poisoned[0][0]}] at offsets {[o for _, o in poisoned]}",
        )
        await made
        took = await until(lambda: d.all_handled(events), 120)
        stamp(sc, f"all 40 changes handled ({took:.1f} s after the traffic ended)")
        await until(
            lambda: all(len(dlq.read_dlq(d.settings, c)) >= before[c] + 5 for c in CONSUMERS), 60
        )

    w = await watched(d, body)
    after = {c: len(dlq.read_dlq(d.settings, c)) - before[c] for c in CONSUMERS}
    keys = [f"{TOPIC}:{p}:{o}" for p, o in poisoned]
    tasks = int(
        await d.one("SELECT count(*) FROM ar_tasks WHERE details->>'dlq_key' = ANY(:k)", k=keys)
    )
    letters = [
        x
        for x in dlq.read_dlq(d.settings, "erp-writer")
        if f"{TOPIC}:{x.original()[1]}:{x.original()[2]}" in keys
    ]
    kinds = Counter(x.headers.get("dlq.error.kind") for x in letters)
    inbox = await d.inbox(events)
    regs, distinct = await d.registrations(events)
    check(
        sc,
        after == dict.fromkeys(CONSUMERS, 5),
        f"each consumer's DLQ got exactly the 5 poison messages ({after})",
    )
    check(sc, kinds == Counter({"bad_json": 3, "invalid_payload": 2}), f"classified: {dict(kinds)}")
    check(sc, tasks == 5, f"one task per poison message, not per consumer ({tasks})")
    check(
        sc,
        all(inbox.get(c) == 40 for c in CONSUMERS) and regs == distinct == 40,
        f"all 40 good changes handled once ({inbox}, {regs} registrations)",
    )
    lag_peak = w.peak("lag")
    check(
        sc,
        lag_peak is not None and lag_peak <= 10,
        f"the partition kept flowing: erp-writer lag peak {lag_peak} (≤ 10)",
    )
    measure(sc, lag_peak=lag_peak, backlog_peak=w.peak("backlog"), series_t_backlog_lag=w.series())


# ------------------------------------------------------------------ 3. consumer crash
async def crash(d: Drill) -> None:
    sc = "crash"
    print("\n3. consumer process killed mid-burst (100 changes)")
    events: list[uuid.UUID] = []
    t: dict[str, Any] = {}
    since = now()

    async def body(w: Watch) -> None:
        stamp(sc, "burst starts: 100 changes, back to back")
        made = asyncio.create_task(d.traffic(100, 0.0, events))
        await until(lambda: _handled_at_least(d, since, 30), 120)
        d.kill_consumers()
        t["killed_done"] = int(
            await d.one(
                "SELECT count(*) FROM inbox i JOIN outbox o ON o.id = i.event_id"
                " WHERE i.consumer = 'erp-writer' AND o.occurred_at >= :t",
                t=since,
            )
        )
        stamp(
            sc,
            f"consumer process killed (taskkill /F /T) with {t['killed_done']} handled by the erp-writer, {len(events)} made",
        )
        await made
        stamp(sc, "burst done: 100 changes")
        restart = time.monotonic()
        d.consumers.start()
        stamp(sc, f"consumers restarted and assigned ({time.monotonic() - restart:.1f} s)")
        took = await until(lambda: d.all_handled(events), 300)
        t["recover_s"] = round(time.monotonic() - restart, 1)
        stamp(sc, f"all 100 handled ({took:.1f} s after the restart)")

    w = await watched(d, body, since)
    inbox = await d.inbox(events)
    regs, distinct = await d.registrations(events)
    dupes = d.lines("kafka message handled", outcome="duplicate")
    check(sc, all(inbox.get(c) == 100 for c in CONSUMERS), f"100 effects per consumer ({inbox})")
    check(sc, regs == distinct == 100, f"0 doubles: {regs} ERP registrations for 100 events")
    measure(
        sc,
        handled_before_kill=t["killed_done"],
        redelivered_and_skipped_after_restart=len(dupes),
        recovery_s=t["recover_s"],
        lag_peak=w.peak("lag"),
        backlog_peak=w.peak("backlog"),
        series_t_backlog_lag=w.series(),
    )


async def _handled_at_least(d: Drill, since: dt.datetime, n: int) -> bool:
    got = await d.one(
        "SELECT count(*) FROM inbox i JOIN outbox o ON o.id = i.event_id"
        " WHERE i.consumer = 'erp-writer' AND o.occurred_at >= :t",
        t=since,
    )
    return int(got) >= n


# ------------------------------------------------------------------ 4. ERP down 2 minutes
async def erp(d: Drill, label: str = "erp") -> None:
    sc = label
    print("\n4. the ERP down for 2 minutes during traffic (36 changes, one every 4 s)")
    flag = d.logdir / "erp-down"
    d.consumers.stop()
    d.consumers.start({"CASHFLOW_KAFKA_FAULT": f"erp_down_file:{flag}"})
    events: list[uuid.UUID] = []
    before = d.dlq_ids()
    t: dict[str, float] = {}

    async def body(w: Watch) -> None:
        stamp(
            sc, "traffic starts: 36 changes, one every 4 s (consumers run with the outage switch)"
        )
        made = asyncio.create_task(d.traffic(36, 4.0, events))
        await asyncio.sleep(10)
        flag.touch()
        t["down"] = time.monotonic()
        stamp(sc, "ERP DOWN (every call fails as a 5xx would)")
        await asyncio.sleep(120)
        flag.unlink()
        t["up"] = time.monotonic()
        stamp(sc, "ERP BACK")
        await made
        stamp(sc, "traffic done: 36 changes")

        async def settled() -> bool:
            dead = set(d.dlq_ids()) - set(before)
            done = (await d.inbox(events)).get("erp-writer", 0)
            return done + len({str(e) for e in events} & dead) >= len(events)

        took = await until(settled, 240)
        t["settled"] = time.monotonic()
        stamp(sc, f"every change handled or dead-lettered ({took:.1f} s after the traffic ended)")

    w = await watched(d, body)
    new = {
        k: v for k, v in d.dlq_ids().items() if k not in before and k in {str(e) for e in events}
    }
    inbox = await d.inbox(events)
    regs, distinct = await d.registrations(events)
    tasks = await d.tasks_for(events)
    first_dlq = d.lines("kafka message dead-lettered", consumer="erp-writer")
    paused = d.lines("consumer paused: dependency down", consumer="erp-writer")
    resumed = d.lines("consumer resumed", consumer="erp-writer")
    retries = d.lines("kafka message failed: retrying in place", consumer="erp-writer")
    for row in first_dlq[:1]:
        stamp(sc, f"first message dead-lettered (log ts {row.get('ts')})")
    for row in paused[:1]:
        stamp(sc, f"erp-writer paused by its ERP breaker (log ts {row.get('ts')})")
    for row in resumed[-1:]:
        stamp(sc, f"erp-writer resumed (log ts {row.get('ts')}, paused {row.get('paused_s')} s)")
    measure(
        sc,
        dead_lettered=len(new),
        tasks_opened=tasks,
        handled_by_erp_writer=inbox.get("erp-writer", 0),
        erp_registrations=regs,
        retries_logged=len(retries),
        breaker_pauses=len(paused),
        lag_peak=w.peak("lag"),
        backlog_peak=w.peak("backlog"),
        settled_s_after_erp_back=round(t["settled"] - t["up"], 1),
        series_t_backlog_lag=w.series(),
    )
    check(
        sc, len(new) == 0, f"no good event dead-lettered by a dependency outage ({len(new)} were)"
    )
    check(sc, regs == distinct, f"no doubles ({regs} registrations, {distinct} events)")
    if new:  # the 5.3 recovery path: a person replays each one, oldest first
        for ident, offset in sorted(new.items(), key=lambda kv: kv[1]):
            subprocess.run(  # noqa: S603
                [sys.executable, "-m", "cashflow.events.dlq", "replay", "erp-writer", str(offset)],
                cwd=BACKEND,
                capture_output=True,
                check=False,
            )
            del ident
        stamp(sc, f"{len(new)} DLQ message(s) replayed (make dlq-replay, oldest first)")
        await until(lambda: _registered_all(d, events), 120)
        regs, distinct = await d.registrations(events)
        stamp(sc, f"after the replays: {distinct}/{len(events)} registered, {regs} registrations")
    check(
        sc,
        regs == distinct == len(events),
        f"in the end every change registered once ({regs}/{len(events)})",
    )
    d.consumers.stop()
    d.consumers.start()


async def _registered_all(d: Drill, events: list[uuid.UUID]) -> bool:
    _, distinct = await d.registrations(events)
    return distinct == len(events)


# ------------------------------------------------------------------ 5. Connect restart
async def connect(d: Drill) -> None:
    sc = "connect"
    print("\n5. Kafka Connect stopped 20 s and started (slot intact) during traffic (30 changes)")
    events: list[uuid.UUID] = []
    t: dict[str, float] = {}

    async def body(w: Watch) -> None:
        stamp(sc, "traffic starts: 30 changes, one every 0.8 s")
        made = asyncio.create_task(d.traffic(30, 0.8, events))
        await asyncio.sleep(5)
        docker("stop", CONNECT_CONTAINER)
        stamp(sc, f"Connect stopped (graceful) after {len(events)} changes")
        await asyncio.sleep(20)
        docker("start", CONNECT_CONTAINER)
        t["start"] = time.monotonic()
        stamp(sc, "Connect started")
        name = kafka.load_connector()["name"]
        took = await until(lambda: connector_running(d.settings, name), 180)
        stamp(sc, f"connector RUNNING again ({took:.1f} s after the start)")
        await made
        took = await until(lambda: d.all_handled(events), 180)
        t["drained"] = time.monotonic()
        stamp(sc, f"all 30 handled ({took:.1f} s after the traffic ended)")

    w = await watched(d, body)
    inbox = await d.inbox(events)
    regs, distinct = await d.registrations(events)
    copies = d.copies(events)
    check(
        sc, all(inbox.get(c) == 30 for c in CONSUMERS), f"no loss: resumed from the slot ({inbox})"
    )
    check(sc, regs == distinct == 30, f"no doubles in effects ({regs} registrations)")
    inactive = [s for s in w.samples if s.active == "f"]
    measure(
        sc,
        slot_inactive_samples=len(inactive),
        wal_held_peak=mb(w.peak("retained")),
        kafka_copies_max=max(copies.values(), default=0),
        events_republished_by_debezium=sum(1 for n in copies.values() if n > 1),
        drain_s_after_connect_start=round(t["drained"] - t["start"], 1),
        series_t_backlog_lag=w.series(),
    )


# ------------------------------------------------------------------ 6. backfill
async def backfill_gap(d: Drill) -> None:
    sc = "backfill"
    print("\n6. a gap (no slot) closed by make outbox-backfill")
    name = kafka.load_connector()["name"]
    base = d.settings.kafka_connect_url
    docker("stop", CONNECT_CONTAINER)
    psql("SELECT pg_drop_replication_slot('cashflow_outbox')")
    stamp(sc, "Connect stopped and the slot dropped (as if it were lost)")
    since = now()
    gap: list[uuid.UUID] = []
    await d.traffic(10, 0.2, gap)
    until_ = now()
    stamp(sc, "10 changes made with no slot (never decoded for Kafka)")
    docker("start", CONNECT_CONTAINER)
    await until(lambda: kafka._http("GET", f"{base}/connectors")[0] == 200, 180)
    for method, path in (("PUT", "stop"), ("DELETE", "offsets"), ("PUT", "resume")):
        code, _ = kafka._http(method, f"{base}/connectors/{name}/{path}")
        print(f"      {method} /connectors/{name}/{path} -> {code}")
        await asyncio.sleep(3)
    try:
        await asyncio.to_thread(kafka.register, d.settings, 120.0)
    except SystemExit as exc:
        check(sc, False, f"the connector came back after the offsets reset ({exc})")
        return
    stamp(sc, "connector re-registered: a new slot from now (KIP-875 offsets reset)")
    after: list[uuid.UUID] = []
    await d.traffic(2, 0.2, after)
    await until(lambda: d.all_handled(after), 120)
    await asyncio.sleep(5)
    missing = await d.inbox(gap)
    check(
        sc,
        await d.all_handled(after) and not missing,
        f"the gap is real: 2 later changes handled, the 10 not ({missing or 'none'})",
    )
    sent = await backfill(d.settings, SLUG, since, until_, dry=False)
    stamp(sc, f"make outbox-backfill published {sent} row(s)")
    took = await until(lambda: d.all_handled(gap), 120)
    regs, distinct = await d.registrations(gap)
    check(
        sc,
        took >= 0 and regs == distinct == 10,
        f"backfilled → handled once ({regs} registrations, {took:.1f} s)",
    )
    again = await backfill(d.settings, SLUG, since, until_, dry=False)
    await asyncio.sleep(8)
    regs, distinct = await d.registrations(gap)
    check(
        sc,
        again == sent and regs == distinct == 10,
        f"backfilled twice ({again} messages again) → still 10 registrations (the inbox skips: {regs})",
    )


# ------------------------------------------------------------------ run
RUNNERS: dict[str, Callable[[Drill], Awaitable[None]]] = {
    "broker": broker,
    "poison": poison,
    "crash": crash,
    "erp": erp,
    "connect": connect,
    "backfill": backfill_gap,
}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", action="append", choices=SCENARIOS, default=[])
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):  # arrows in the output; see schema_check
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    chosen = args.scenario or list(SCENARIOS)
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
    d = Drill(settings, sessions)
    started = time.monotonic()
    try:
        await d.prepare()
        print(f"0. drill tenant {SLUG}; {len(d.invoices)} invoices; connector {name} RUNNING")
        d.consumers.start()
        print("   consumers up and assigned")
        await asyncio.sleep(2)
        print("   docker stats --no-stream:")
        for line in docker_stats().splitlines():
            print(f"      {line}")
        print(f"   the consumers' Python process (3 groups): {d.consumers.memory_mb() or 0:.0f} MB")
        for sc in chosen:
            await RUNNERS[sc](d)
        print("\n   docker stats --no-stream (end):")
        for line in docker_stats().splitlines():
            print(f"      {line}")
        print(f"   the consumers' Python process: {d.consumers.memory_mb() or 0:.0f} MB")
    finally:
        d.consumers.stop()
        await engine.dispose()
        if started_temporal:
            compose("stop", "temporal")
            print("   Temporal stopped again (the drill started it)")

    print("\ntimeline (UTC):")
    for at, sc, what in timeline:
        print(f"   {at}  {sc:<8} {what}")
    failed = [(sc, w) for sc, ok, w in results if not ok]
    print(
        f"\n{len(results) - len(failed)}/{len(results)} checks passed in {time.monotonic() - started:.0f} s"
    )
    for sc in chosen:
        mine = [ok for s, ok, _ in results if s == sc]
        print(f"   {sc:<9} {'PASS' if all(mine) else 'FAIL'} ({sum(mine)}/{len(mine)})")
    print("DRILL OK" if not failed else "DRILL FOUND PROBLEMS")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
