"""The 5.3 Kafka consumer loop without Kafka or Postgres (ADR-034, BLUEPRINT 10.5).

- a message → our Event, and every poison class → `Poison` (never retried);
- which errors are retried in place, the backoff schedule (1, 2, 4, 8, 16 s, equal jitter);
- the DLQ headers;
- the order: the Postgres commit first, then the offset commit (a fake consumer records it);
- a duplicate is committed and skipped, a poison message goes to the DLQ and the partition
  moves on, retries exhausted → DLQ, a stop during a wait leaves the offset alone;
- rebalance: what's done is handed back for commit on revoke, nothing on lost;
- the dev-only fault injection is refused in prod.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from temporalio.service import RPCError, RPCStatusCode

from cashflow.config import AppEnv, EventsBackend
from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.events import kafka_consumers as kc
from cashflow.events.bus import CONSUMERS, BeforeCommit, Event
from cashflow.events.catalog import topics_for
from cashflow.events.kafka_consumers import (
    BACKOFF_S,
    MAX_ATTEMPTS,
    TP,
    ConsumerLoop,
    Faults,
    OffsetBook,
    Poison,
    Raw,
    backoff_s,
    dlq_headers,
    dlq_topic,
    flaky_opener,
    is_transient,
    outage_opener,
    parse,
)
from cashflow.events.kafka_run import (
    WrongBackend,
    consumer_config,
    producer_config,
    require_kafka_backend,
)
from tests.conftest import make_settings

TENANT = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
EVENT = uuid.UUID("00000000-0000-4000-8000-0000000000e1")
T0 = dt.datetime(2026, 12, 2, 10, 0, tzinfo=dt.UTC)


def envelope(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "event_id": str(EVENT),
        "event_type": "ar.payment.applied",
        "schema_version": 1,
        "tenant_id": str(TENANT),
        "occurred_at": "2026-12-02T10:00:00Z",
        "partition_key": f"{TENANT}:inv",
        "aggregate_type": "invoice",
        "aggregate_id": str(uuid.uuid4()),
        "payload": PAYMENT,
    }
    return base | over


# A payload its schema accepts (5.4: consumers check it; events/schemas/ar.payment.applied/v1.json)
PAYMENT: dict[str, Any] = {
    "proposal_id": "9bf97e6f-e9cc-405f-9cbf-b407c0d9664a",
    "bank_line_id": "01a23792-9f71-730a-8af3-ccc479f147ea",
    "invoice_id": "01a23792-9f72-7fb3-a25b-4d80de90f05c",
    "invoice_number": "INV-2026-0076",
    "amount": "10.00",
    "currency": "AED",
    "value_date": "2026-11-10",
    "method": "manual",
    "approved_by": None,
}


def raw(
    value: bytes | None = None,
    *,
    tenant: str | None = str(TENANT),
    offset: int = 7,
    extra: tuple[tuple[str, bytes], ...] = (),
    **over: Any,
) -> Raw:
    headers: tuple[tuple[str, bytes], ...] = (("id", str(EVENT).encode()),)
    if tenant is not None:
        headers += (("tenant_id", tenant.encode()),)
    kind = over.get("event_type", "ar.payment.applied")
    headers += (("event_type", str(kind).encode()), ("schema_version", b"1"), *extra)
    if value is None:
        value = json.dumps(envelope(**over)).encode()
    return Raw("cashflow.invoice", 1, offset, f"{TENANT}:inv".encode(), value, headers)


# ------------------------------------------------------------------ parsing


def test_a_valid_message_becomes_the_event() -> None:
    event = parse(raw())
    assert event == Event(EVENT, TENANT, "ar.payment.applied", envelope()["payload"], 1)


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        (raw(tenant=None), "missing_tenant"),
        (raw(tenant="not-a-uuid"), "missing_tenant"),
        (raw(b""), "bad_json"),
        (raw(b"{not json"), "bad_json"),
        (raw(b"\xff\xfe"), "bad_json"),
        (raw(b"[1, 2]"), "bad_json"),
        (raw(event_type="ar.unheard_of"), "unknown_event_type"),
        (raw(event_type=None), "bad_envelope"),
        (raw(schema_version=None), "missing_schema_version"),
        (raw(schema_version=2), "unknown_schema_version"),
        (raw(schema_version="1"), "unknown_schema_version"),
        (raw(schema_version=True), "unknown_schema_version"),
        (raw(event_id="nope"), "bad_envelope"),
        (raw(tenant_id=str(uuid.uuid4())), "tenant_mismatch"),
        (raw(event_id=str(uuid.uuid4())), "bad_envelope"),  # differs from the id header
        (raw(payload=None), "bad_envelope"),
        (raw(payload=["a"]), "bad_envelope"),
    ],
)
def test_every_poison_class_is_refused(message: Raw, kind: str) -> None:
    with pytest.raises(Poison) as caught:
        parse(message)
    assert caught.value.kind == kind
    assert not is_transient(caught.value)


def test_a_missing_schema_version_without_the_key_is_poison_too() -> None:
    body = envelope()
    del body["schema_version"]
    with pytest.raises(Poison, match="missing_schema_version"):
        parse(raw(json.dumps(body).encode()))


# ------------------------------------------------------------------ errors, waits, DLQ


@pytest.mark.parametrize(
    ("exc", "transient"),
    [
        (TransientConnectorError("ERP 503"), True),
        (TimeoutError(), True),
        (ConnectionRefusedError(), True),
        (OperationalError("SELECT 1", {}, Exception("connection refused")), True),
        (RPCError("down", RPCStatusCode.UNAVAILABLE, b""), True),
        (RuntimeError("something new"), True),  # unknown: retried, then DLQ
        (PermanentConnectorError("invoice gone"), False),
        (KeyError("invoice_id"), False),
        (ValueError("bad uuid"), False),
        (IntegrityError("INSERT", {}, Exception("fk")), False),
        (RPCError("bad", RPCStatusCode.INVALID_ARGUMENT, b""), False),
    ],
)
def test_which_errors_are_retried_in_place(exc: BaseException, transient: bool) -> None:
    assert is_transient(exc) is transient


def test_the_backoff_is_1_2_4_8_16_seconds_with_equal_jitter() -> None:
    assert BACKOFF_S == (1.0, 2.0, 4.0, 8.0, 16.0)
    assert MAX_ATTEMPTS == 6
    assert [backoff_s(r, lambda: 1.0) for r in range(1, 6)] == list(BACKOFF_S)
    assert [backoff_s(r, lambda: 0.0) for r in range(1, 6)] == [b / 2 for b in BACKOFF_S]
    assert sum(backoff_s(r) for r in range(1, 6)) <= 31.0


def test_dlq_headers_say_where_from_and_why() -> None:
    old = (("dlq.error.class", b"Old"), ("dlq.attempts", b"9"))
    headers = dlq_headers(
        raw(extra=old), "erp-writer", ValueError("x" * 900), 3, T0, T0 + dt.timedelta(seconds=7)
    )
    h = dict(headers)
    assert [k for k, _ in headers].count("dlq.attempts") == 1  # the older round is dropped
    assert h["tenant_id"] == str(TENANT).encode() and h["id"] == str(EVENT).encode()
    assert h["dlq.consumer"] == b"erp-writer"
    assert h["dlq.original.topic"] == b"cashflow.invoice"
    assert h["dlq.original.partition"] == b"1"
    assert h["dlq.original.offset"] == b"7"
    assert h["dlq.original.key"] == f"{TENANT}:inv".encode()
    assert h["dlq.error.class"] == b"ValueError"
    assert h["dlq.error.kind"] == b"handler"
    assert len(h["dlq.error.message"]) == 500
    assert h["dlq.attempts"] == b"3"
    assert h["dlq.first.failure"] == b"2026-12-02T10:00:00.000+00:00"
    assert h["dlq.last.failure"] == b"2026-12-02T10:00:07.000+00:00"
    assert dlq_topic("erp-writer") == "cashflow.dlq.erp-writer"


def test_the_offset_book() -> None:
    book = OffsetBook()
    book.done("t", 0, 4)
    book.done("t", 0, 5)
    book.done("t", 1, 9)
    assert book.pending() == {("t", 0): 6, ("t", 1): 10}  # the NEXT offset to read
    assert book.pending([("t", 1)]) == {("t", 1): 10}
    book.committed({("t", 0): 6})
    assert book.pending() == {("t", 1): 10}
    book.done("t", 1, 10)
    book.committed({("t", 1): 10})  # a later message was done meanwhile: keep it
    assert book.pending() == {("t", 1): 11}
    book.forget([("t", 1)])
    assert book.pending() == {}


# ------------------------------------------------------------------ the loop, with fakes


class FakeSource:
    def __init__(self, log: list[str], fail_commits: int = 0) -> None:
        self.log, self.fail_commits = log, fail_commits
        self.commits: list[dict[TP, int]] = []

    async def next(self, timeout_s: float) -> Raw | None:
        return None

    async def pause(self) -> None:
        self.log.append("pause")

    async def resume(self) -> None:
        self.log.append("resume")

    async def rewind(self, raw: Raw) -> None:
        self.log.append(f"rewind@{raw.offset}")

    async def commit(self, offsets: Mapping[TP, int]) -> None:
        if self.fail_commits:
            self.fail_commits -= 1
            raise RuntimeError("REBALANCE_IN_PROGRESS")
        self.log.append("offset-commit")
        self.commits.append(dict(offsets))


class FakeSink:
    def __init__(self, fail: int = 0) -> None:
        self.sent: list[tuple[str, bytes | None, bytes | None, dict[str, bytes]]] = []
        self.fail = fail

    async def publish(
        self, topic: str, key: bytes | None, value: bytes | None, headers: list[tuple[str, bytes]]
    ) -> None:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("broker down")
        self.sent.append((topic, key, value, dict(headers)))


class Handler:
    name = "erp-writer"


class Crashed(BaseException):
    """os._exit never returns: nothing after it runs, no `except Exception` sees it."""


class Harness:
    """A loop whose `process` is replaced: it records the Postgres commit and can fail."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        failures: list[BaseException] | None = None,
        fresh: bool = True,
        faults: Faults | None = None,
        sink_fail: int = 0,
        commit_fail: int = 0,
    ) -> None:
        self.log: list[str] = []
        self.attempts: list[int] = []
        self.waits: list[float] = []
        self.failures = list(failures or [])
        self.source = FakeSource(self.log, commit_fail)
        self.sink = FakeSink(sink_fail)
        self.stop = asyncio.Event()
        self.dead: list[tuple[str, int]] = []

        async def process(
            sessions: Any, handler: Any, event: Event, before_commit: BeforeCommit | None = None
        ) -> bool:
            self.attempts.append(event.attempt)
            if self.failures:
                raise self.failures.pop(0)
            if before_commit is not None:
                await before_commit(None, fresh)  # type: ignore[arg-type]
            self.log.append("postgres-commit")
            return fresh

        async def record(sessions: Any, r: Raw, consumer: str, exc: Any, attempts: int) -> None:
            self.dead.append((type(exc).__name__, attempts))

        async def pause(stop: asyncio.Event, seconds: float) -> bool:
            self.waits.append(seconds)
            return stop.is_set()

        def crash(where: str) -> None:
            self.log.append(f"crash {where}")
            raise Crashed(where)

        monkeypatch.setattr(kc, "process", process)
        monkeypatch.setattr(kc, "record_dead_letter", record)
        self.loop = ConsumerLoop(
            Handler(),  # type: ignore[arg-type]
            frozenset({"ar.payment.applied"}),
            None,  # type: ignore[arg-type]
            self.source,
            self.sink,
            self.stop,
            faults=faults,
            clock=lambda: T0,
            rand=lambda: 1.0,
            on_crash=crash,
            pause=pause,
        )


async def test_the_offset_is_committed_only_after_the_postgres_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch)
    assert await h.loop.handle(raw(offset=41)) == "done"
    assert h.log == ["postgres-commit", "offset-commit"]
    assert h.source.commits == [{("cashflow.invoice", 1): 42}]


async def test_a_duplicate_is_skipped_by_the_inbox_and_still_committed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, fresh=False)
    assert await h.loop.handle(raw()) == "duplicate"
    assert h.log == ["postgres-commit", "offset-commit"]


async def test_a_type_this_consumer_does_not_want_is_committed_without_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch)
    assert await h.loop.handle(raw(event_type="ar.invoice.synced")) == "skipped"
    assert h.attempts == [] and h.log == ["offset-commit"]


async def test_a_poison_message_goes_to_the_dlq_and_the_partition_moves_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch)
    poison = raw(b"{oops", offset=10)
    assert await h.loop.handle(poison) == "dlq"
    assert await h.loop.handle(raw(offset=11)) == "done"
    assert h.attempts == [1]  # the poison message never reached the handler
    [(topic, key, value, headers)] = h.sink.sent
    assert topic == "cashflow.dlq.erp-writer"
    assert (key, value) == (poison.key, b"{oops")  # the original bytes, for a replay
    assert headers["dlq.error.kind"] == b"bad_json" and headers["dlq.attempts"] == b"1"
    assert h.dead == [("Poison", 1)]
    assert h.source.commits == [{("cashflow.invoice", 1): 11}, {("cashflow.invoice", 1): 12}]


async def test_a_payload_that_breaks_its_schema_goes_to_the_dlq_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.4: a wanted event whose payload its schema refuses can never be handled: DLQ, once."""
    h = Harness(monkeypatch)
    bad = raw(payload=PAYMENT | {"amount": 10.0}, offset=12)
    assert await h.loop.handle(bad) == "dlq"
    [(_, _, _, headers)] = h.sink.sent
    assert headers["dlq.error.kind"] == b"invalid_payload"
    assert b"amount" in headers["dlq.error.message"]
    assert h.attempts == [] and h.dead == [("Poison", 1)]


async def test_unknown_payload_fields_are_tolerated_and_unwanted_types_never_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch)
    assert await h.loop.handle(raw(payload=PAYMENT | {"added_by_a_newer_producer": 1})) == "done"
    # an event type this consumer skips: its payload isn't this consumer's business
    assert await h.loop.handle(raw(event_type="ar.invoice.synced", payload={"x": 1})) == "skipped"
    assert h.sink.sent == []


async def test_an_older_version_reaches_the_handler_upcast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A v1 message after ar.payment.applied moved to v2 (value_date → paid_on, a fake v2)."""
    from cashflow.events import contracts, upcasters

    v1 = contracts.schema("ar.payment.applied", 1)
    props = {k: x for k, x in v1["properties"].items() if k != "value_date"}
    v2 = v1 | {
        "properties": props | {"paid_on": v1["properties"]["value_date"]},
        "required": [r if r != "value_date" else "paid_on" for r in v1["required"]],
    }
    schemas = {t: dict(vs) for t, vs in contracts._all().items()}
    schemas["ar.payment.applied"] = {1: v1, 2: v2}
    monkeypatch.setattr(contracts, "_all", lambda: schemas)
    contracts._validator.cache_clear()
    monkeypatch.setitem(
        upcasters.UPCASTERS,
        ("ar.payment.applied", 1),
        lambda p: {k: x for k, x in p.items() if k != "value_date"} | {"paid_on": p["value_date"]},
    )
    seen: list[Event] = []

    async def process(sessions: Any, handler: Any, event: Event, before: Any = None) -> bool:
        seen.append(event)
        return True

    h = Harness(monkeypatch)
    monkeypatch.setattr(kc, "process", process)
    try:
        assert await h.loop.handle(raw()) == "done"  # written as v1
    finally:
        contracts._validator.cache_clear()
    [event] = seen
    assert event.schema_version == 2 and event.payload["paid_on"] == "2026-11-10"
    assert "value_date" not in event.payload


async def test_transient_errors_are_retried_in_place_then_succeed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, failures=[TransientConnectorError("503"), TimeoutError()])
    assert await h.loop.handle(raw()) == "done"
    assert h.attempts == [1, 2, 3]
    assert h.waits == [1.0, 2.0]
    assert h.sink.sent == [] and h.dead == []


async def test_retries_exhausted_go_to_the_dlq(monkeypatch: pytest.MonkeyPatch) -> None:
    # 5.5: a transient error no dependency's breaker claims (here a timeout) keeps the 5.3
    # road; an ERP / Temporal / Postgres outage pauses instead (test_consumer_breaker.py).
    h = Harness(monkeypatch, failures=[TimeoutError("read timed out")] * 6)
    assert await h.loop.handle(raw()) == "dlq"
    assert h.attempts == [1, 2, 3, 4, 5, 6]
    assert h.waits == [1.0, 2.0, 4.0, 8.0, 16.0]  # 31 s at most on this partition
    assert h.sink.sent[0][3]["dlq.attempts"] == b"6"
    assert h.dead == [("TimeoutError", 6)]
    assert h.log == ["offset-commit"]


async def test_a_permanent_error_goes_to_the_dlq_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch, failures=[PermanentConnectorError("gone")])
    assert await h.loop.handle(raw()) == "dlq"
    assert h.attempts == [1] and h.waits == []


async def test_the_offset_waits_until_the_dlq_has_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, sink_fail=2)
    assert await h.loop.handle(raw(b"bad")) == "dlq"
    assert len(h.waits) == 2 and len(h.sink.sent) == 1
    assert h.log == ["offset-commit"]


async def test_a_stop_during_a_wait_leaves_the_offset_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, failures=[TimeoutError()])
    h.stop.set()
    assert await h.loop.handle(raw()) == "stopped"
    assert h.source.commits == []  # redelivered to the next owner


async def test_a_refused_commit_is_kept_and_handed_over_on_revoke(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, commit_fail=1)
    assert await h.loop.handle(raw(offset=3)) == "done"
    assert h.source.commits == []
    assert await h.loop.revoked([("cashflow.invoice", 1), ("cashflow.invoice", 2)]) == {
        ("cashflow.invoice", 1): 4
    }
    assert await h.loop.revoked([("cashflow.invoice", 1)]) == {}  # handed over once
    await h.loop.handle(raw(offset=5))
    h.loop.lost([("cashflow.invoice", 1)])
    assert h.loop.book.pending() == {}


async def test_crash_after_the_postgres_commit_never_commits_the_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, faults=Faults(crash_after_db=True, event_id=EVENT))
    with pytest.raises(Crashed):
        await h.loop.handle(raw())
    assert h.log == ["postgres-commit", "crash after the Postgres commit, before the offset commit"]


async def test_crash_before_the_postgres_commit_happens_inside_the_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, faults=Faults(crash_before_db=True))
    with pytest.raises(Crashed):
        await h.loop.handle(raw())
    assert h.log == ["crash inside the transaction, before the Postgres commit"]


async def test_a_crash_aimed_at_another_event_or_consumer_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, faults=Faults(crash_after_db=True, event_id=uuid.uuid4()))
    assert await h.loop.handle(raw()) == "done"
    h = Harness(monkeypatch, faults=Faults(crash_before_db=True, consumer="signaller"))
    assert await h.loop.handle(raw()) == "done"


async def test_the_loop_stops_between_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    h.stop.set()
    await asyncio.wait_for(h.loop.run(poll_s=0.01), 1)


# ------------------------------------------------------------------ faults, config


def test_fault_injection_is_refused_in_prod_and_parsed_elsewhere() -> None:
    assert Faults.from_env({}, AppEnv.PROD) == Faults()
    with pytest.raises(RuntimeError, match="dev and test only"):
        Faults.from_env({"CASHFLOW_KAFKA_FAULT": "crash_after_db"}, AppEnv.PROD)
    env = {"CASHFLOW_KAFKA_FAULT": "crash_after_db", "CASHFLOW_KAFKA_FAULT_EVENT": str(EVENT)}
    assert Faults.from_env(env, AppEnv.DEV) == Faults(crash_after_db=True, event_id=EVENT)
    assert Faults.from_env({"CASHFLOW_KAFKA_FAULT": "transient:2"}, AppEnv.DEV).erp_failures == 2
    quiet = Faults.from_env({"CASHFLOW_KAFKA_FAULT": "unattributed:6"}, AppEnv.DEV)
    assert (quiet.erp_failures, quiet.erp_unattributed) == (6, True)
    with pytest.raises(ValueError, match="unknown"):
        Faults.from_env({"CASHFLOW_KAFKA_FAULT": "explode"}, AppEnv.DEV)


async def test_the_flaky_erp_fails_n_times_then_answers() -> None:
    calls: list[uuid.UUID] = []

    async def real(s: Any, tenant: uuid.UUID) -> None:
        calls.append(tenant)

    flaky = flaky_opener(real, 2)
    for _ in range(2):
        with pytest.raises(TransientConnectorError, match="injected"):
            await flaky(None, TENANT)  # type: ignore[arg-type]
    assert await flaky(None, TENANT) is None  # type: ignore[arg-type]
    assert calls == [TENANT]
    timeouts = flaky_opener(real, 1, unattributed=True)
    with pytest.raises(TimeoutError, match="injected"):
        await timeouts(None, TENANT)  # type: ignore[arg-type]


async def test_the_erp_outage_lasts_while_its_file_exists(tmp_path: Path) -> None:
    flag = tmp_path / "erp-down"
    env = {"CASHFLOW_KAFKA_FAULT": f"erp_down_file:{flag}"}
    assert Faults.from_env(env, AppEnv.DEV).erp_down_file == str(flag)
    calls: list[uuid.UUID] = []

    async def real(s: Any, tenant: uuid.UUID) -> None:
        calls.append(tenant)

    erp = outage_opener(real, flag)
    assert await erp(None, TENANT) is None  # type: ignore[arg-type]
    flag.touch()
    with pytest.raises(TransientConnectorError, match="outage"):
        await erp(None, TENANT)  # type: ignore[arg-type]
    flag.unlink()
    assert await erp(None, TENANT) is None  # type: ignore[arg-type]
    assert calls == [TENANT, TENANT]


def test_offsets_are_ours_and_the_prefetch_is_small() -> None:
    conf = consumer_config(make_settings(), "erp-writer")
    assert conf["group.id"] == "cashflow.erp-writer"
    assert conf["enable.auto.commit"] is False and conf["enable.auto.offset.store"] is False
    assert conf["auto.offset.reset"] == "earliest"
    assert conf["queued.max.messages.kbytes"] <= 1024
    assert conf["max.poll.interval.ms"] > sum(BACKOFF_S) * 1000


def test_our_producers_hash_keys_like_debezium_and_wait_for_all_replicas() -> None:
    conf = producer_config(make_settings())
    # Java's default partitioner (murmur2): a replayed key lands where Debezium put it.
    assert conf["partitioner"] == "murmur2_random"
    assert conf["acks"] == "all" and conf["enable.idempotence"] is True
    assert consumer_config(make_settings(), "x")["broker.address.family"] == "v4"  # localhost


def test_the_kafka_consumers_refuse_the_postgres_backend() -> None:
    s = make_settings()
    assert s.events_backend is EventsBackend.POSTGRES  # the default stays
    with pytest.raises(WrongBackend):
        require_kafka_backend(s)
    require_kafka_backend(s.model_copy(update={"events_backend": EventsBackend.KAFKA}))


def test_each_consumer_subscribes_to_its_event_types_topics() -> None:
    assert topics_for(CONSUMERS["erp-writer"]) == ["cashflow.invoice"]
    assert topics_for(CONSUMERS["signaller"]) == [
        "cashflow.dispute",
        "cashflow.invoice",
        "cashflow.outbound_message",
    ]
    assert topics_for(CONSUMERS["collections"]) == [
        "cashflow.collection_case",
        "cashflow.dispute",
        "cashflow.einvoice_submission",
        "cashflow.email",
        "cashflow.invoice",
        "cashflow.outbound_message",
        "cashflow.sales_hold",
    ]


async def test_no_task_without_a_tenant() -> None:
    assert await kc.record_dead_letter(None, raw(tenant=None), "x", ValueError(), 1) is None  # type: ignore[arg-type]
