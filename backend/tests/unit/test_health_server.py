"""The 6.2 health endpoints of the worker and event processes (cashflow.observability.health)
and the event loop's heartbeat (cashflow.events.run.loop)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import pytest

from cashflow.events import run as events_run
from cashflow.observability.health import (
    CheckFailed,
    HealthServer,
    Heartbeat,
    flag_check,
    heartbeat_check,
    maybe_serve,
    run_checks,
    workers_check,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def request(port: int, raw: bytes) -> tuple[int, dict[str, object] | None, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(raw)
    await writer.drain()
    data = await reader.read()
    writer.close()
    await writer.wait_closed()
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, (json.loads(body) if body else None), head


async def get(port: int, path: str) -> tuple[int, dict[str, object] | None]:
    status, body, _ = await request(port, f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    return status, body


async def ok() -> None:
    return None


async def boom() -> None:
    raise ConnectionRefusedError("postgres://secret-host:5432")


async def hang() -> None:
    await asyncio.sleep(60)


# ------------------------------------------------------------------ the HTTP server
async def test_livez_and_readyz_pass() -> None:
    async with HealthServer(0, host="127.0.0.1", live={"loops": ok}, ready={"db": ok}) as s:
        live = await get(s.bound_port, "/livez")
        assert live == (200, {"status": "ok", "checks": {"loops": "ok"}})
        status, body = await get(s.bound_port, "/readyz")
        assert status == 200
        assert body == {"status": "ok", "checks": {"loops": "ok", "db": "ok"}}


async def test_a_failing_dependency_fails_readiness_only() -> None:
    async with HealthServer(0, host="127.0.0.1", live={"loops": ok}, ready={"db": boom}) as s:
        assert (await get(s.bound_port, "/livez"))[0] == 200
        status, body = await get(s.bound_port, "/readyz")
        assert status == 503
        assert body == {"status": "fail", "checks": {"loops": "ok", "db": "fail"}}


async def test_the_error_text_never_reaches_the_response() -> None:
    async with HealthServer(0, host="127.0.0.1", live={}, ready={"db": boom}) as s:
        _, _, raw = await request(s.bound_port, b"GET /readyz HTTP/1.1\r\n\r\n")
        _, body = await get(s.bound_port, "/readyz")
        assert b"secret-host" not in raw
        assert "secret-host" not in json.dumps(body)


async def test_a_hung_check_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cashflow.observability.health.CHECK_TIMEOUT_S", 0.05)
    assert await run_checks({"slow": hang, "fine": ok}) == {"slow": "fail", "fine": "ok"}


async def test_unknown_path_method_and_garbage() -> None:
    async with HealthServer(0, host="127.0.0.1", live={}, ready={}) as s:
        assert (await get(s.bound_port, "/metrics"))[0] == 404
        status, _, _ = await request(s.bound_port, b"POST /livez HTTP/1.1\r\n\r\n")
        assert status == 405
        status, _, _ = await request(s.bound_port, b"\x16\x03\x01 nonsense\r\n\r\n")
        assert status == 400


async def test_head_has_no_body_and_query_is_ignored() -> None:
    async with HealthServer(0, host="127.0.0.1", live={"x": ok}, ready={}) as s:
        status, body, head = await request(s.bound_port, b"HEAD /livez?verbose=1 HTTP/1.1\r\n\r\n")
        assert status == 200
        assert body is None
        assert b"Content-Length:" in head


async def test_an_oversized_request_is_refused() -> None:
    async with HealthServer(0, host="127.0.0.1", live={}, ready={}) as s:
        huge = b"GET /livez HTTP/1.1\r\nX: " + b"a" * 20_000 + b"\r\n\r\n"
        status, _, _ = await request(s.bound_port, huge)
        assert status == 400


async def test_port_zero_setting_means_off() -> None:
    assert await maybe_serve(0, live={}, ready={}) is None


# ------------------------------------------------------------------ checks
async def test_heartbeat_liveness_and_readiness() -> None:
    clock = FakeClock()
    beat = Heartbeat("poller", clock=clock)
    live = heartbeat_check([beat], 120)
    ready = heartbeat_check([beat], 60, ok_only=True)
    await live()
    await ready()
    clock.now += 61
    beat.beat(ok=False)  # the loop turns but its dependency fails
    await live()
    with pytest.raises(CheckFailed, match="poller"):
        await ready()
    beat.beat(ok=True)
    await ready()
    clock.now += 121  # the loop stopped turning: stuck
    with pytest.raises(CheckFailed, match="stale: poller"):
        await live()


@dataclass
class FakeWorker:
    task_queue: str
    is_running: bool = True


async def test_workers_check_names_the_stopped_queue() -> None:
    wf, io = FakeWorker("wf"), FakeWorker("io")
    check = workers_check([wf, io])
    await check()
    io.is_running = False
    with pytest.raises(CheckFailed, match="workers stopped: io"):
        await check()


async def test_flag_check() -> None:
    alive = [True]
    check = flag_check("a consumer loop", lambda: alive[0])
    await check()
    alive[0] = False
    with pytest.raises(CheckFailed, match="a consumer loop is not running"):
        await check()


# ------------------------------------------------------------------ the event loop's beats
async def test_event_loop_beats_on_success_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events_run, "IDLE_S", 0.0)
    monkeypatch.setattr(events_run, "ERROR_PAUSE_S", 0.0)
    clock = FakeClock()
    beat = Heartbeat("signaller", clock=clock)
    stop = asyncio.Event()
    outcomes = [1, "fail", 0]
    seen: list[tuple[float, float]] = []

    async def step() -> int:
        clock.now += 10
        outcome = outcomes.pop(0)
        if not outcomes:
            stop.set()
        if outcome == "fail":
            raise RuntimeError("db down")
        assert isinstance(outcome, int)
        return outcome

    real_beat = beat.beat

    def recording_beat(ok: bool = True) -> None:
        real_beat(ok)
        seen.append((beat.last, beat.last_ok))

    monkeypatch.setattr(beat, "beat", recording_beat)
    await events_run.loop("signaller", step, 100, stop, beat)
    assert seen == [(1010.0, 1010.0), (1020.0, 1010.0), (1030.0, 1030.0)]
