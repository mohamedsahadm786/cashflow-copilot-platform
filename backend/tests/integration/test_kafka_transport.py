"""The 5.3 Kafka transport against the real database, with a fake Kafka client (CI has no
broker; the live proof is `make events-consumers-proof`).

What it proves, through the real `bus.process` (inbox + handler in one tenant transaction)
and the real DLQ task writer:
- the same message delivered twice → the handler's effect once (one inbox row);
- a crash inside the transaction leaves nothing; the redelivery does the work once;
- a crash after the Postgres commit (offset not committed) → the redelivery is skipped;
- two transient failures → done on attempt 3, no DLQ;
- a poison message → DLQ + one task in its tenant (also when two consumers dead-letter it),
  and the next message on the partition is processed;
- a message for a tenant that doesn't exist → DLQ (the inbox's foreign key refuses it).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Mapping
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.connectors.base import TransientConnectorError
from cashflow.events import contracts
from cashflow.events.bus import Event
from cashflow.events.kafka_consumers import TP, ConsumerLoop, Faults, Raw
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app

pytestmark = pytest.mark.integration

TABLES = ("ar_tasks", "inbox")


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Crashed(BaseException):
    pass


class Source:
    def __init__(self) -> None:
        self.commits: list[dict[TP, int]] = []

    async def next(self, timeout_s: float) -> Raw | None:
        return None

    async def commit(self, offsets: Mapping[TP, int]) -> None:
        self.commits.append(dict(offsets))

    async def pause(self) -> None:  # 5.5: a dependency's breaker opened
        pass

    async def resume(self) -> None:
        pass

    async def rewind(self, raw: Raw) -> None:
        pass


class Sink:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, bytes]]] = []

    async def publish(
        self, topic: str, key: bytes | None, value: bytes | None, headers: list[tuple[str, bytes]]
    ) -> None:
        self.sent.append((topic, dict(headers)))


class Writer:
    """Stands in for a handler: its effect is one audit-like row it writes in the session."""

    name = "erp-writer"

    def __init__(self, fail: int = 0) -> None:
        self.calls: list[int] = []
        self.fail = fail

    async def handle(self, s: AsyncSession, event: Event) -> None:
        self.calls.append(event.attempt)
        if len(self.calls) <= self.fail:
            raise TransientConnectorError(f"ERP 503 (call {len(self.calls)})")


class Stack:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], tenant: uuid.UUID) -> None:
        self.sessions, self.tenant = sessions, tenant

    def message(self, offset: int, event_id: uuid.UUID, tenant: uuid.UUID | None = None) -> Raw:
        t = tenant or self.tenant
        value = {
            "event_id": str(event_id),
            "event_type": "ar.payment.applied",
            "schema_version": 1,
            "tenant_id": str(t),
            # 5.4: consumers check the payload against its schema: the schema's own example
            "payload": contracts.schema("ar.payment.applied")["examples"][0],
        }
        headers = (("id", str(event_id).encode()), ("tenant_id", str(t).encode()))
        return Raw("cashflow.invoice", 0, offset, b"k", json.dumps(value).encode(), headers)

    def loop(
        self, handler: Any, faults: Faults | None = None, name: str | None = None
    ) -> tuple[ConsumerLoop, Source, Sink]:
        source, sink = Source(), Sink()
        if name:
            handler.name = name

        def crash(where: str) -> None:
            raise Crashed(where)

        async def no_wait(stop: asyncio.Event, seconds: float) -> bool:
            return False

        loop = ConsumerLoop(
            handler,
            frozenset({"ar.payment.applied"}),
            self.sessions,
            source,
            sink,
            asyncio.Event(),
            faults=faults,
            on_crash=crash,
            pause=no_wait,
        )
        return loop, source, sink

    async def count(self, sql: str, **params: object) -> int:
        async with tenant_transaction(self.sessions, self.tenant) as s:
            return int(await s.scalar(text(sql), params) or 0)

    async def inbox(self, event_id: uuid.UUID) -> int:
        return await self.count("SELECT count(*) FROM inbox WHERE event_id = :e", e=event_id)


@pytest.fixture
async def stack() -> AsyncIterator[Stack]:
    async with running_app() as app:
        tid = uuid.uuid4()
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
                {"i": tid, "s": f"kt-{tid.hex[:8]}"},
            )
        yield Stack(app.state.sessionmaker, tid)
        await drop_tenant(app, tid, TABLES)


async def test_a_duplicate_delivery_has_its_effect_once(stack: Stack) -> None:
    writer = Writer()
    loop, source, _ = stack.loop(writer)
    event = uuid.uuid4()
    assert await loop.handle(stack.message(5, event)) == "done"
    assert await loop.handle(stack.message(5, event)) == "duplicate"  # e.g. an offset reset
    assert writer.calls == [1]
    assert await stack.inbox(event) == 1
    assert source.commits == [{("cashflow.invoice", 0): 6}] * 2


async def test_a_crash_before_the_postgres_commit_leaves_nothing(stack: Stack) -> None:
    event = uuid.uuid4()
    loop, source, _ = stack.loop(Writer(), Faults(crash_before_db=True, event_id=event))
    with pytest.raises(Crashed):
        await loop.handle(stack.message(1, event))
    assert await stack.inbox(event) == 0 and source.commits == []
    writer = Writer()
    again, _, _ = stack.loop(writer)  # the restarted process; Kafka redelivers
    assert await again.handle(stack.message(1, event)) == "done"
    assert writer.calls == [1] and await stack.inbox(event) == 1


async def test_a_crash_after_the_postgres_commit_is_skipped_on_redelivery(stack: Stack) -> None:
    event = uuid.uuid4()
    first = Writer()
    loop, source, _ = stack.loop(first, Faults(crash_after_db=True, event_id=event))
    with pytest.raises(Crashed):
        await loop.handle(stack.message(2, event))
    assert first.calls == [1] and await stack.inbox(event) == 1 and source.commits == []
    second = Writer()
    again, source2, _ = stack.loop(second)
    assert await again.handle(stack.message(2, event)) == "duplicate"
    assert second.calls == [] and await stack.inbox(event) == 1
    assert source2.commits == [{("cashflow.invoice", 0): 3}]


async def test_two_transient_failures_then_done_on_attempt_3(stack: Stack) -> None:
    writer = Writer(fail=2)
    loop, _, sink = stack.loop(writer)
    event = uuid.uuid4()
    assert await loop.handle(stack.message(3, event)) == "done"
    assert writer.calls == [1, 2, 3]
    assert sink.sent == [] and await stack.inbox(event) == 1  # the failed tries rolled back


async def test_a_poison_message_is_dead_lettered_with_one_task(stack: Stack) -> None:
    poison = Raw(
        "cashflow.invoice", 0, 9, b"k", b"{not json", (("tenant_id", str(stack.tenant).encode()),)
    )
    writer = Writer()
    loop, source, sink = stack.loop(writer)
    other, _, other_sink = stack.loop(Writer(), name="collections")
    assert await loop.handle(poison) == "dlq"
    assert await other.handle(poison) == "dlq"  # its own group, its own DLQ
    event = uuid.uuid4()
    assert await loop.handle(stack.message(10, event)) == "done"  # the partition moves on
    assert [t for t, _ in sink.sent] == ["cashflow.dlq.erp-writer"]
    assert [t for t, _ in other_sink.sent] == ["cashflow.dlq.collections"]
    assert sink.sent[0][1]["dlq.error.kind"] == b"bad_json"
    async with tenant_transaction(stack.sessions, stack.tenant) as s:
        tasks = (
            await s.execute(text("SELECT kind, status, assignee_role, details FROM ar_tasks"))
        ).all()
    assert len(tasks) == 1  # one per original message
    kind, status, role, details = tasks[0]
    assert (kind, status, role) == ("manual_action", "open", "tenant_admin")
    assert details["dlq_key"] == "cashflow.invoice:0:9"
    assert details["consumers"] == ["collections", "erp-writer"]
    assert source.commits[-1] == {("cashflow.invoice", 0): 11}


async def test_an_unknown_tenant_is_dead_lettered(stack: Stack) -> None:
    writer = Writer()
    loop, source, sink = stack.loop(writer)
    stranger = uuid.uuid4()
    assert await loop.handle(stack.message(4, uuid.uuid4(), tenant=stranger)) == "dlq"
    assert sink.sent[0][1]["dlq.error.class"] == b"IntegrityError"
    assert sink.sent[0][1]["dlq.attempts"] == b"1"  # a foreign key won't change on a retry
    assert source.commits == [{("cashflow.invoice", 0): 5}]
