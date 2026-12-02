"""5.5 (ADR-034 amendment): a dependency outage pauses the consumer instead of filling the DLQ.

Found by the chaos drill: with the ERP down for 2 minutes, the erp-writer dead-lettered a good
payment every ~31 s. Now an error that says "the ERP / Temporal / Postgres is down" counts on
that system's breaker; open → pause, hold the message, probe every 15 s, resume on success.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from temporalio.service import RPCError, RPCStatusCode

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.events import contracts
from cashflow.events import kafka_consumers as kc
from cashflow.events.bus import BeforeCommit, Event
from cashflow.events.dependencies import SETTINGS, Dependency, breakers, dependency_of
from cashflow.events.kafka_consumers import MAX_ATTEMPTS, TP, ConsumerLoop, Raw
from cashflow.llm.breaker import BreakerState

TENANT = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
T0 = dt.datetime(2026, 12, 2, 10, 0, tzinfo=dt.UTC)


def raw(offset: int = 7, partition: int = 1) -> Raw:
    event = uuid.uuid4()
    value = {
        "event_id": str(event),
        "event_type": "ar.payment.applied",
        "schema_version": 1,
        "tenant_id": str(TENANT),
        "payload": contracts.schema("ar.payment.applied")["examples"][0],
    }
    headers = (("id", str(event).encode()), ("tenant_id", str(TENANT).encode()))
    return Raw("cashflow.invoice", partition, offset, b"k", json.dumps(value).encode(), headers)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class Source:
    """Records pause/resume/rewind; each poll while paused moves the clock by `poll_s`."""

    def __init__(self, clock: Clock, strays: list[Raw] | None = None) -> None:
        self.clock, self.strays = clock, list(strays or [])
        self.calls: list[str] = []
        self.commits: list[dict[TP, int]] = []
        self.on_poll: Any = None

    async def next(self, timeout_s: float) -> Raw | None:
        await asyncio.sleep(0)  # a real poll yields: a rebalance callback may run
        self.clock.t += timeout_s
        self.calls.append("poll")
        if self.on_poll is not None:
            self.on_poll()
        return self.strays.pop(0) if self.strays else None

    async def commit(self, offsets: Mapping[TP, int]) -> None:
        self.commits.append(dict(offsets))

    async def pause(self) -> None:
        self.calls.append("pause")

    async def resume(self) -> None:
        self.calls.append("resume")

    async def rewind(self, r: Raw) -> None:
        self.calls.append(f"rewind@{r.offset}")


class Sink:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def publish(self, topic: str, key: Any, value: Any, headers: Any) -> None:
        self.sent.append(topic)


class H:
    name = "erp-writer"


class Rig:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, failures: list[BaseException], **kw: Any
    ) -> None:
        self.clock = Clock()
        self.source = Source(self.clock, kw.pop("strays", None))
        self.sink = Sink()
        self.stop = asyncio.Event()
        self.failures = list(failures)
        self.attempts: list[int] = []
        self.dead: list[str] = []

        async def process(s: Any, h: Any, e: Event, before: BeforeCommit | None = None) -> bool:
            self.attempts.append(e.attempt)
            if self.failures:
                raise self.failures.pop(0)
            return True

        async def record(s: Any, r: Raw, consumer: str, exc: Any, attempts: int) -> None:
            self.dead.append(type(exc).__name__)

        async def wait(stop: asyncio.Event, seconds: float) -> bool:
            self.clock.t += seconds
            return stop.is_set()

        monkeypatch.setattr(kc, "process", process)
        monkeypatch.setattr(kc, "record_dead_letter", record)
        self.breakers = breakers(self.clock)
        self.loop = ConsumerLoop(
            H(),  # type: ignore[arg-type]
            frozenset({"ar.payment.applied"}),
            None,  # type: ignore[arg-type]
            self.source,
            self.sink,
            self.stop,
            clock=lambda: T0,
            rand=lambda: 1.0,
            pause=wait,
            dependency_breakers=self.breakers,
            monotonic=self.clock,
            **kw,
        )


def down(n: int) -> list[BaseException]:
    return [TransientConnectorError("ERP 503") for _ in range(n)]


def test_errors_are_attributed_to_the_system_that_is_down() -> None:
    assert dependency_of(TransientConnectorError("503")) is Dependency.ERP
    assert dependency_of(RPCError("x", RPCStatusCode.UNAVAILABLE, b"")) is Dependency.TEMPORAL
    assert dependency_of(OperationalError("s", {}, Exception("conn"))) is Dependency.POSTGRES
    # the message's own problem, or nothing we can attribute: no breaker
    for exc in (
        PermanentConnectorError("paid"),
        IntegrityError("s", {}, Exception("dup")),
        RPCError("x", RPCStatusCode.INVALID_ARGUMENT, b""),
        TimeoutError(),
        RuntimeError("?"),
        ValueError("bad"),
    ):
        assert dependency_of(exc) is None, exc
    assert SETTINGS.consecutive_failures < MAX_ATTEMPTS  # it opens before the DLQ could


async def test_an_erp_outage_pauses_and_waits_instead_of_dead_lettering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 3 failures open the breaker; 4 failed probes (the ERP still down); the 5th probe works.
    rig = Rig(monkeypatch, down(3 + 4))
    assert await rig.loop.handle(raw()) == "done"
    assert rig.dead == [] and rig.sink.sent == []  # nothing in the DLQ, no task
    assert rig.attempts == [1, 2, 3, 3, 3, 3, 3, 3]  # attempts stop counting while open
    calls = rig.source.calls
    assert calls[0] == "pause" and calls[-1] == "resume" and calls.count("pause") == 1
    assert calls.count("poll") >= 4 * SETTINGS.open_s  # polled every 1 s: stays in its group
    assert rig.source.commits == [{("cashflow.invoice", 1): 8}]  # committed once, after
    assert rig.breakers[Dependency.ERP].state is BreakerState.CLOSED


async def test_the_next_messages_flow_once_the_breaker_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig(monkeypatch, down(3))
    assert [await rig.loop.handle(raw(o)) for o in (7, 8, 9)] == ["done"] * 3
    assert rig.attempts == [1, 2, 3, 3, 1, 1]


async def test_a_short_blip_never_opens_the_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, down(2))
    assert await rig.loop.handle(raw()) == "done"
    assert "pause" not in rig.source.calls and rig.attempts == [1, 2, 3]


async def test_poison_and_permanent_errors_still_go_to_the_dlq_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig(monkeypatch, [PermanentConnectorError("the invoice is paid in the ERP")])
    assert await rig.loop.handle(raw()) == "dlq"
    assert rig.dead == ["PermanentConnectorError"] and "pause" not in rig.source.calls
    poison = Raw("cashflow.invoice", 1, 9, b"k", b"{oops", raw().headers)
    assert await rig.loop.handle(poison) == "dlq"


async def test_errors_we_cannot_attribute_keep_the_5_3_retries_then_dlq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig(monkeypatch, [RuntimeError("?") for _ in range(MAX_ATTEMPTS)])
    assert await rig.loop.handle(raw()) == "dlq"
    assert rig.attempts == list(range(1, MAX_ATTEMPTS + 1)) and "pause" not in rig.source.calls


async def test_a_probe_that_fails_for_another_reason_ends_the_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig(monkeypatch, [*down(3), PermanentConnectorError("refused")])
    assert await rig.loop.handle(raw()) == "dlq"
    assert rig.source.calls[-1] == "resume"
    assert await rig.loop.handle(raw(8)) == "done"  # the breaker isn't stuck half-open


async def test_a_stop_while_paused_leaves_the_offset_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, down(50))
    rig.source.on_poll = rig.stop.set
    assert await rig.loop.handle(raw()) == "stopped"
    assert rig.source.commits == [] and rig.dead == []


async def test_a_rebalance_that_takes_the_held_partition_drops_the_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig(monkeypatch, down(50))
    loop = rig.loop

    def revoke() -> None:
        asyncio.get_running_loop().create_task(loop.revoked([("cashflow.invoice", 1)]))

    rig.source.on_poll = revoke
    assert await loop.handle(raw()) == "lost"
    assert rig.source.commits == [] and rig.source.calls[-1] == "resume"


async def test_a_message_from_a_newly_assigned_partition_is_put_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stray = raw(40, partition=2)
    rig = Rig(monkeypatch, down(3), strays=[stray])
    assert await rig.loop.handle(raw()) == "done"
    calls = rig.source.calls
    assert "rewind@40" in calls and calls[calls.index("rewind@40") + 1] == "pause"
