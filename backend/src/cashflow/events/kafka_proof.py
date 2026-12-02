"""The 5.2 proof on the real stack: the outbox reaches Kafka through Debezium, exactly once.

    make events-kafka-proof      (make events-up + make debezium-register first)

1. **One real domain change** through the app's code: a controller approves a payment
   proposal and it is applied (`approve` + `apply_proposal`, one transaction, as the API
   does). That writes two outbox rows (`ar.approval.recorded`, `ar.payment.applied`). Each
   must appear **exactly once** on its aggregate's topic, with key = `partition_key`, the
   headers (`id` = event id, `tenant_id`, `event_type`, `schema_version`) and the envelope +
   payload equal to the row.
2. **Connect stopped**, three more changes made, Connect started: all six events arrive,
   none twice (Debezium resumes from the replication slot's confirmed position).
3. **The slot's WAL stays bounded:** `max_slot_wal_keep_size = 1GB`, the slot isn't `lost`,
   it retained WAL while Connect was down, and after the restart (and some unrelated WAL
   written in another database) the confirmed position catches up with the server's.

It uses its own tenant (`kafka-proof`, created on the first run; its rows are proof data),
never the demo tenant: the demo's review lines stay for the demos. Prints PASS/FAIL per check.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.auth.approvals import Approver, approve, seed_default_limits
from cashflow.config import Settings, load_settings
from cashflow.db.enums import ActorType, ApprovalSubject, Role
from cashflow.events import kafka
from cashflow.matching.service import apply_proposal
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

SLUG = "kafka-proof"
CONNECT = "cashflow-connect-1"
POSTGRES = "cashflow-postgres-1"
ARRIVAL_S = 90.0  # how long an event may take to show up on its topic
CATCH_UP_S = 120.0  # how long the slot may take to catch up (heartbeat 10 s, offsets 10 s)
SEGMENT = 16 * 1024 * 1024  # one WAL segment: "caught up" = less than this behind

results: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> bool:
    results.append((ok, what))
    print(f"   {'PASS' if ok else 'FAIL'}  {what}")
    return ok


def psql(sql: str, db: str = "cashflow") -> str:
    """A superuser query inside the Postgres container (slot facts need no app grants)."""
    done = subprocess.run(  # noqa: S603  (fixed program; our SQL)
        ["docker", "exec", POSTGRES, "psql", "-U", "postgres", "-d", db, "-tAX", "-c", sql],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def docker(*args: str) -> None:
    subprocess.run(["docker", *args], capture_output=True, check=True)  # noqa: S603, S607


@dataclass
class Proof:
    sessions: async_sessionmaker[AsyncSession]
    tenant_id: uuid.UUID
    controller: uuid.UUID
    customer_id: uuid.UUID
    statement_id: uuid.UUID


async def setup(sessions: async_sessionmaker[AsyncSession], slug: str = SLUG) -> Proof:
    """The proof tenant: one controller, the default limits, a customer, a statement."""
    found = [t for t in await list_active_tenants(sessions) if t.slug == slug]
    tid = found[0].tenant_id if found else uuid.uuid4()
    async with tenant_transaction(sessions, tid) as s:
        if not found:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, 'Kafka proof')"),
                {"i": tid, "s": slug},
            )
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role)"
                    " VALUES (:t, 'controller@kafka-proof.example', 'Proof controller',"
                    " 'controller')"
                ),
                {"t": tid},
            )
            await seed_default_limits(s, tid)
            await s.execute(
                text(
                    "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                    " payment_terms_days) VALUES (:t, 'KP1', 'Proof Customer',"
                    " 'proof customer', 30)"
                ),
                {"t": tid},
            )
            await s.execute(
                text(
                    "INSERT INTO bank_statements (tenant_id, file_name, file_sha256, object_key,"
                    " format, account_iban, statement_date, opening_balance, closing_balance,"
                    " line_count) VALUES (:t, 'kafka-proof.sta', :h, 'kafka-proof', 'mt940',"
                    " 'AE070331234567890123456', '2026-11-10', 0, 0, 0)"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2},
            )
        controller = await s.scalar(text("SELECT id FROM users WHERE role = 'controller'"))
        customer = await s.scalar(text("SELECT id FROM customers WHERE erp_id = 'KP1'"))
        statement = await s.scalar(text("SELECT id FROM bank_statements LIMIT 1"))
    if not (controller and customer and statement):
        sys.exit(f"the {slug} tenant is incomplete: delete it or fix it by hand")
    return Proof(sessions, tid, controller, customer, statement)


async def one_change(p: Proof, amount: str = "1000.00") -> dict[uuid.UUID, dict[str, Any]]:
    """A review line + its proposal (fixture rows), then the real change: approve + apply.
    Returns the outbox rows the change wrote, by event id."""
    proposal_id = uuid.uuid4()
    n = uuid.uuid4().hex[:10]
    async with tenant_transaction(p.sessions, p.tenant_id) as s:
        line_no = await s.scalar(text("SELECT coalesce(max(line_no), 0) + 1 FROM bank_lines"))
        line_id = await s.scalar(
            text(
                "INSERT INTO bank_lines (tenant_id, statement_id, line_no, value_date, amount,"
                " direction, status, unapplied_amount) VALUES (:t, :st, :n, '2026-11-10', :a,"
                " 'credit', 'review', :a) RETURNING id"
            ),
            {"t": p.tenant_id, "st": p.statement_id, "n": line_no, "a": Decimal(amount)},
        )
        invoice_id = await s.scalar(
            text(
                "INSERT INTO invoices (tenant_id, customer_id, erp_id, number, issue_date,"
                " due_date, total_amount, open_amount) VALUES (:t, :c, :n, :n, '2026-10-01',"
                " '2026-11-01', :a, :a) RETURNING id"
            ),
            {"t": p.tenant_id, "c": p.customer_id, "n": f"KP-{n}", "a": Decimal(amount)},
        )
        await s.execute(
            text(
                "INSERT INTO payment_allocations (tenant_id, bank_line_id, invoice_id,"
                " proposal_id, amount, confidence, method, reason, status) VALUES (:t, :l, :i,"
                " :p, :a, 0.9, 'ai:llm', 'kafka proof', 'pending_review')"
            ),
            {"t": p.tenant_id, "l": line_id, "i": invoice_id, "p": proposal_id, "a": amount},
        )
    async with tenant_transaction(p.sessions, p.tenant_id) as s:  # the domain change
        who = Approver(user_id=p.controller, tenant_id=p.tenant_id, role=Role.CONTROLLER)
        await approve(s, who, ApprovalSubject.PAYMENT_PROPOSAL, proposal_id)
        await apply_proposal(
            s, p.tenant_id, proposal_id, actor_type=ActorType.USER, actor_id=p.controller
        )
    async with tenant_transaction(p.sessions, p.tenant_id) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT id, tenant_id, event_type, schema_version, aggregate_type,"
                    " aggregate_id, partition_key, payload, occurred_at FROM outbox"
                    " WHERE aggregate_id IN (:p, :i)"
                ),
                {"p": proposal_id, "i": invoice_id},
            )
        ).mappings()
        return {r["id"]: dict(r) for r in rows}


def on_topics(topics: set[str]) -> dict[str, list[kafka.Message]]:
    """event id → every message carrying it, across `topics`."""
    seen: dict[str, list[kafka.Message]] = {}
    for topic in sorted(topics):
        for m in kafka.read_topic(topic):
            seen.setdefault(m.headers.get("id", "?"), []).append(m)
    return seen


def topics_of(events: dict[uuid.UUID, dict[str, Any]]) -> set[str]:
    return {kafka.topic_for(e["aggregate_type"]) for e in events.values()}


def wait_for(
    events: dict[uuid.UUID, dict[str, Any]], began: float
) -> tuple[dict[str, list[kafka.Message]], float]:
    """Read the topics until every event is there (or time runs out)."""
    while True:
        seen = on_topics(topics_of(events))
        if all(str(e) in seen for e in events) or time.monotonic() - began > ARRIVAL_S:
            return seen, time.monotonic() - began
        time.sleep(2)


def matches(m: kafka.Message, row: dict[str, Any]) -> bool:
    v = m.value
    return (
        m.key == row["partition_key"]
        and m.headers.get("tenant_id") == str(row["tenant_id"])
        and m.headers.get("event_type") == row["event_type"]
        and m.headers.get("schema_version") == str(row["schema_version"])
        and v.get("event_id") == str(row["id"])
        and v.get("tenant_id") == str(row["tenant_id"])
        and v.get("event_type") == row["event_type"]
        and v.get("schema_version") == row["schema_version"]
        and v.get("partition_key") == row["partition_key"]
        and bool(v.get("occurred_at"))
        and v.get("payload") == row["payload"]
    )


def latency_ms(events: dict[uuid.UUID, dict[str, Any]], seen: dict[str, list[Any]]) -> int:
    """The slowest event: Kafka's write time minus the outbox row's commit-time stamp."""
    worst = 0
    for e, row in events.items():
        for m in seen.get(str(e), []):
            if m.timestamp_ms is not None:
                worst = max(worst, m.timestamp_ms - int(row["occurred_at"].timestamp() * 1000))
    return worst


def exactly_once(events: dict[uuid.UUID, dict[str, Any]], seen: dict[str, list[Any]]) -> bool:
    return all(len(seen.get(str(e), [])) == 1 for e in events)


def slot() -> dict[str, str]:
    row = psql(
        "SELECT active, wal_status,"
        " pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint,"
        " pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)::bigint,"
        " coalesce(safe_wal_size, -1) FROM pg_replication_slots"
        " WHERE slot_name = 'cashflow_outbox'"  # kafka.SLOT
    )
    if not row:
        return {}
    active, status, retained, behind, safe = row.split("|")
    return {
        "active": active,
        "wal_status": status,
        "retained": retained,
        "behind": behind,
        "safe": safe,
    }


def mb(n: str | int) -> str:
    return f"{int(n) / 1024 / 1024:.2f} MB"


def connector_running(settings: Settings, name: str) -> bool:
    st = kafka.status(settings, name)
    if not st:
        return False
    states = [st.get("connector", {}).get("state")] + [t.get("state") for t in st["tasks"]]
    return bool(st["tasks"]) and all(s == "RUNNING" for s in states)


async def main() -> None:
    settings = load_settings()
    name = kafka.load_connector()["name"]
    if not connector_running(settings, name):
        sys.exit("the connector isn't RUNNING: make events-up, then make debezium-register")
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    started = time.monotonic()
    try:
        p = await setup(sessions)
        print(f"0. proof tenant {SLUG} ({p.tenant_id}); connector {name} RUNNING")

        print("1. one domain change (approve + apply a payment) -> its events on Kafka")
        began = time.monotonic()
        first = await one_change(p)
        seen, took = wait_for(first, began)
        for e in first.values():
            print(f"   {e['event_type']:<22} -> {kafka.topic_for(e['aggregate_type'])}  {e['id']}")
        check(len(first) == 2, f"the change wrote 2 outbox rows ({len(first)})")
        check(
            exactly_once(first, seen),
            f"each event on its topic exactly once (in Kafka {latency_ms(first, seen)} ms after"
            f" the commit; read back by the tool in {took:.1f} s)",
        )
        check(
            all(any(matches(m, first[e]) for m in seen.get(str(e), [])) for e in first),
            "key = partition_key; headers id/tenant_id/event_type/schema_version; envelope +"
            " payload equal to the row",
        )

        print("2. Connect stopped; 3 changes; Connect started")
        before = slot()
        if not before:
            sys.exit(f"no replication slot {kafka.SLOT}: is the connector registered?")
        docker("stop", CONNECT)
        down_at = time.monotonic()
        later: dict[uuid.UUID, dict[str, Any]] = {}
        for _ in range(3):
            later |= await one_change(p)
        psql(  # unrelated WAL in another database: the slot must not keep it forever
            "CREATE TABLE IF NOT EXISTS kafka_proof_wal (x text);"
            " INSERT INTO kafka_proof_wal SELECT repeat('x', 1000) FROM generate_series(1, 40000);"
            " DROP TABLE kafka_proof_wal;",
            db="postgres",
        )
        down = slot()
        burst = int(down["behind"]) - int(before["behind"])
        print(f"   ~{mb(burst)} of WAL written while down (40,000 rows in another database)")
        print(
            f"   while down: slot active={down.get('active')}, retained {mb(down['retained'])}"
            f" (before {mb(before['retained'])})"
        )
        check(down.get("active") == "f", "with Connect down the slot is inactive")
        check(
            int(down["retained"]) > int(before["retained"]), "the slot keeps the WAL it still needs"
        )
        docker("start", CONNECT)
        while not connector_running(settings, name):
            if time.monotonic() - down_at > ARRIVAL_S:
                break
            time.sleep(2)
        print(f"   connector RUNNING again {time.monotonic() - down_at:.1f} s after the stop")
        seen, took = wait_for(later, time.monotonic())
        check(len(later) == 6, f"the 3 changes wrote 6 outbox rows ({len(later)})")
        check(
            exactly_once(later, seen),
            f"all 6 arrived, none twice (in Kafka {latency_ms(later, seen) / 1000:.1f} s after their"
            " commits, Connect's downtime included)",
        )
        again = on_topics(topics_of(first))
        check(exactly_once(first, again), "step 1's events were not re-published")

        print("3. the slot's WAL stays bounded")
        cap = psql("SHOW max_slot_wal_keep_size")
        level = psql("SHOW wal_level")
        check(
            cap == "1GB" and level == "logical", f"wal_level={level}, max_slot_wal_keep_size={cap}"
        )
        caught = time.monotonic()
        now = slot()
        while int(now["behind"]) >= SEGMENT and time.monotonic() - caught < CATCH_UP_S:
            time.sleep(5)
            now = slot()
        print(
            f"   now: active={now['active']} wal_status={now['wal_status']} retained"
            f" {mb(now['retained'])}, confirmed {mb(now['behind'])} behind, safe_wal_size"
            f" {mb(now['safe']) if int(now['safe']) >= 0 else 'n/a'}"
        )
        check(now["wal_status"] in ("reserved", "extended"), f"slot not lost ({now['wal_status']})")
        check(
            burst >= 2 * SEGMENT and int(now["behind"]) < SEGMENT,
            f"the slot moved past the {mb(burst)} of unrelated WAL: {mb(now['behind'])} behind"
            f" ({time.monotonic() - caught:.0f} s after the check began)",
        )
    finally:
        await engine.dispose()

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
