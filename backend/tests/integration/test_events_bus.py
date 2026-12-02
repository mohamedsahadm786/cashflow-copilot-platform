"""The Postgres-mode event bus against the real database (BUILD_GUIDE 2.3b; BLUEPRINT 10.3).

What it proves:
- the poller turns each event into one delivery per interested consumer, marks it
  dispatched, and two pollers at the same moment never deliver an event twice;
- a consumer handles a delivery once: a redelivery is skipped by the inbox;
- a failing handler is retried after 2 s and 10 s, then the delivery is `dead`;
- a consumer that dies holding a delivery loses nothing: after the lease it is claimed again;
- the app role still sees only its tenant's deliveries (RLS), and only the two functions
  read across tenants;
- 5.4: a payload that breaks its schema is never written (the change rolls back with it); a
  stored event the consumer can't read (an unknown schema version) is `dead` at once.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.events import contracts
from cashflow.events.bus import Event, consume_once, dispatch_once
from cashflow.events.outbox import add_event
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app

pytestmark = pytest.mark.integration

TABLES = ("event_deliveries", "inbox", "outbox")


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


def _payload(event_type: str) -> dict[str, Any]:
    """A payload its schema accepts (5.4: add_event checks it): the schema's own example, with
    a fresh bank line id where the type has one."""
    example = dict(contracts.schema(event_type)["examples"][0])
    if "bank_line_id" in example:
        example["bank_line_id"] = str(uuid.uuid4())
    return example


class Bus:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID) -> None:
        self.app, self.tenant_id = app, tenant_id
        self.sessions = app.state.sessionmaker

    async def emit(self, event_type: str, n: int = 1) -> list[uuid.UUID]:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            return [
                await add_event(
                    s,
                    tenant_id=self.tenant_id,
                    event_type=event_type,
                    aggregate_type="invoice",
                    aggregate_id=uuid.uuid4(),
                    payload=_payload(event_type),
                )
                for _ in range(n)
            ]

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def drain(self) -> None:
        while await dispatch_once(self.sessions):
            pass

    async def make_due(self) -> None:
        """Jump over a retry wait or a lease, as if the time had passed."""
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            await s.execute(text("UPDATE event_deliveries SET next_attempt_at = now()"))


@pytest.fixture
async def bus() -> AsyncIterator[Bus]:
    async with running_app() as app:
        tid = uuid.uuid4()
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
                {"i": tid, "s": f"ev-{tid.hex[:8]}"},
            )
        yield Bus(app, tid)
        await drop_tenant(app, tid, TABLES)


class Recorder:
    name = "signaller"

    def __init__(self, fail_times: int = 0) -> None:
        self.calls: list[uuid.UUID] = []
        self.fail_times = fail_times

    async def handle(self, s: AsyncSession, event: Event) -> None:
        self.calls.append(event.event_id)
        if len(self.calls) <= self.fail_times:
            raise RuntimeError(f"temporal unavailable (try {len(self.calls)})")


# ------------------------------------------------------------------ the poller


async def test_the_poller_routes_each_event_to_its_consumers_once(bus: Bus) -> None:
    wanted = await bus.emit("ar.payment.applied", 2)
    nobody = await bus.emit("ar.invoice.synced")  # no consumer wants it (yet)
    await bus.drain()
    deliveries = await bus.rows("SELECT consumer, event_id, status FROM event_deliveries")
    assert sorted((d.consumer, d.event_id, d.status) for d in deliveries) == sorted(
        # 4.1: the `collections` consumer wants payments too (it wakes the invoice's case).
        (c, e, "pending")
        for e in wanted
        for c in ("collections", "erp-writer", "signaller")
    )
    undispatched = await bus.rows("SELECT id FROM outbox WHERE dispatched_at IS NULL")
    assert undispatched == []
    assert nobody[0] not in {d.event_id for d in deliveries}


async def test_two_pollers_at_the_same_moment_never_deliver_twice(bus: Bus) -> None:
    events = await bus.emit("ar.payment.applied", 150)
    await asyncio.gather(*(bus.drain() for _ in range(2)))
    rows = await bus.rows("SELECT event_id FROM event_deliveries WHERE consumer = 'signaller'")
    assert sorted(r.event_id for r in rows) == sorted(events)  # each exactly once


# ------------------------------------------------------------------ consumers


async def test_a_delivery_is_handled_once_and_a_redelivery_is_skipped(bus: Bus) -> None:
    [event] = await bus.emit("ar.payment.applied")
    await bus.drain()
    handler = Recorder()
    assert await consume_once(bus.sessions, handler) >= 1
    assert handler.calls.count(event) == 1
    [row] = await bus.rows(
        "SELECT status, attempts FROM event_deliveries"
        " WHERE event_id = :e AND consumer = 'signaller'",
        e=event,
    )
    assert (row.status, row.attempts) == ("done", 1)
    # The same event delivered again (e.g. a replayed outbox): the inbox stops the work.
    async with tenant_transaction(bus.sessions, bus.tenant_id) as s:
        await s.execute(text("UPDATE event_deliveries SET status = 'pending', done_at = NULL"))
    await consume_once(bus.sessions, handler)
    assert handler.calls.count(event) == 1
    assert len(await bus.rows("SELECT 1 FROM inbox WHERE event_id = :e", e=event)) == 1


async def test_a_failing_handler_is_retried_after_2_s_and_10_s_then_dead(bus: Bus) -> None:
    [event] = await bus.emit("ar.payment.applied")
    await bus.drain()
    handler = Recorder(fail_times=3)
    query = (
        "SELECT status, attempts, last_error,"
        " round(extract(epoch FROM next_attempt_at - now())) AS wait_s"
        " FROM event_deliveries WHERE event_id = :e AND consumer = 'signaller'"
    )
    waits = []
    for _ in range(3):
        await consume_once(bus.sessions, handler)
        [row] = await bus.rows(query, e=event)
        waits.append((row.status, row.attempts, row.wait_s))
        await bus.make_due()
    assert [(s, a) for s, a, _ in waits] == [("pending", 1), ("pending", 2), ("dead", 3)]
    assert [w for _, _, w in waits[:2]] == [2, 10]
    assert row.last_error == "RuntimeError: temporal unavailable (try 3)"
    # Dead stays dead: nothing claims it again.
    await consume_once(bus.sessions, handler)
    assert handler.calls.count(event) == 3
    # The failed tries left no inbox row behind (each rolled back with its transaction).
    assert await bus.rows("SELECT 1 FROM inbox WHERE event_id = :e", e=event) == []


async def test_a_consumer_that_dies_holding_a_delivery_loses_nothing(bus: Bus) -> None:
    [event] = await bus.emit("ar.payment.applied")
    await bus.drain()
    async with bus.sessions() as s, s.begin():  # claimed... and then the process died
        claimed = (
            await s.execute(text("SELECT * FROM event_deliveries_claim('signaller', 100, 60)"))
        ).all()
    assert event in {c.event_id for c in claimed}
    handler = Recorder()
    await consume_once(bus.sessions, handler)
    assert event not in handler.calls  # leased: hidden for 60 s
    await bus.make_due()  # the lease ran out
    await consume_once(bus.sessions, handler)
    assert handler.calls.count(event) == 1
    [row] = await bus.rows(
        "SELECT status, attempts FROM event_deliveries"
        " WHERE event_id = :e AND consumer = 'signaller'",
        e=event,
    )
    assert (row.status, row.attempts) == ("done", 2)


async def test_the_app_role_sees_no_deliveries_without_a_tenant(bus: Bus) -> None:
    await bus.emit("ar.payment.applied")
    await bus.drain()
    async with bus.sessions() as s, s.begin():
        assert (await s.execute(text("SELECT count(*) FROM event_deliveries"))).scalar_one() == 0
        assert (await s.execute(text("SELECT count(*) FROM outbox"))).scalar_one() == 0


# ------------------------------------------------------------------ 5.1: the outbox review
class _Boom(Exception):
    pass


async def test_the_event_commits_and_rolls_back_with_its_change(bus: Bus) -> None:
    """ADR-006: `add_event` writes into the caller's transaction, so a change and its event
    are one unit. A failure after both were written leaves neither; a commit keeps both,
    with the envelope's columns filled (BLUEPRINT 10.1: tenant, event id, type, version)."""
    aggregate = uuid.uuid4()

    async def change_and_announce(name: str, fail: bool) -> uuid.UUID:
        async with tenant_transaction(bus.sessions, bus.tenant_id) as s:
            await s.execute(text("UPDATE tenants SET name = :n"), {"n": name})
            event_id = await add_event(
                s,
                tenant_id=bus.tenant_id,
                event_type="ar.invoice.synced",
                aggregate_type="invoice",
                aggregate_id=aggregate,
                payload=_payload("ar.invoice.synced") | {"number": name},
            )
            if fail:
                raise _Boom
        return event_id

    with pytest.raises(_Boom):
        await change_and_announce("rolled back", fail=True)
    assert await bus.rows("SELECT 1 FROM tenants WHERE name = 'rolled back'") == []
    assert await bus.rows("SELECT 1 FROM outbox WHERE aggregate_id = :a", a=aggregate) == []

    event_id = await change_and_announce("committed", fail=False)
    assert len(await bus.rows("SELECT 1 FROM tenants WHERE name = 'committed'")) == 1
    [row] = await bus.rows(
        "SELECT id, tenant_id, event_type, aggregate_type, partition_key, schema_version,"
        " occurred_at, dispatched_at, payload FROM outbox WHERE aggregate_id = :a",
        a=aggregate,
    )
    assert (row.id, row.tenant_id, row.event_type) == (event_id, bus.tenant_id, "ar.invoice.synced")
    assert (row.aggregate_type, row.schema_version) == ("invoice", 1)
    assert row.partition_key == f"{bus.tenant_id}:{aggregate}"
    assert row.occurred_at is not None and row.dispatched_at is None
    assert row.payload["number"] == "committed"


# ------------------------------------------------------------------ 5.4 schema contracts
async def test_a_payload_that_breaks_its_schema_is_never_written(bus: Bus) -> None:
    aggregate = uuid.uuid4()
    with pytest.raises(contracts.InvalidEvent, match="amount"):
        async with tenant_transaction(bus.sessions, bus.tenant_id) as s:
            await s.execute(text("UPDATE tenants SET name = 'bad event'"))
            await add_event(
                s,
                tenant_id=bus.tenant_id,
                event_type="ar.payment.applied",
                aggregate_type="invoice",
                aggregate_id=aggregate,
                payload=_payload("ar.payment.applied") | {"amount": 10.5},
            )
    assert await bus.rows("SELECT 1 FROM tenants WHERE name = 'bad event'") == []
    assert await bus.rows("SELECT 1 FROM outbox WHERE aggregate_id = :a", a=aggregate) == []


async def test_a_stored_event_of_an_unknown_version_is_dead_at_once(bus: Bus) -> None:
    [event] = await bus.emit("ar.payment.applied")
    async with tenant_transaction(bus.sessions, bus.tenant_id) as s:
        # A row a newer producer wrote (v9): this consumer has no schema or upcaster for it.
        await s.execute(text("UPDATE outbox SET schema_version = 9 WHERE id = :e"), {"e": event})
    await bus.drain()
    handler = Recorder()
    await consume_once(bus.sessions, handler)
    assert event not in handler.calls
    [row] = await bus.rows(
        "SELECT status, attempts, last_error FROM event_deliveries"
        " WHERE event_id = :e AND consumer = 'signaller'",
        e=event,
    )
    assert (row.status, row.attempts) == ("dead", 1)
    assert row.last_error.startswith("Unreadable: unknown_schema_version")
    assert await bus.rows("SELECT 1 FROM inbox WHERE event_id = :e", e=event) == []
