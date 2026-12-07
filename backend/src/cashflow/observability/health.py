"""Health endpoints for the processes that have no HTTP server of their own (6.2, ADR-037).

The api and mcp answer `/healthz` and `/readyz` themselves. The workers (`worker-workflows`,
`worker-agents`) and the event processes (`events.run`, `events.kafka_run`) only talk to
Temporal, Postgres or Kafka, so Kubernetes had nothing to probe. When `HEALTH_PORT` is set
(the chart sets 8090; 0 = off, the laptop default) each of them serves:

    GET /livez    liveness: "is this process still doing its job?" Only facts inside the
                  process: the Temporal workers are running, every event loop has ticked
                  recently. Never a dependency (a database blip must not restart every pod).
    GET /readyz   readiness: liveness + the dependencies it needs right now (Temporal's
                  health service, `SELECT 1`). A failing pod is not restarted; a rollout
                  waits for it, and a PodDisruptionBudget counts it as unavailable.

Both answer 200 `{"status": "ok", "checks": {...}}` or 503 with the failing check's name;
never an error text (hosts, users go to the log only, like the api's /readyz).

A deliberately small HTTP/1.1 server on asyncio streams (GET/HEAD, one request per
connection, bounded request size and read time): the probe is the only client, and a web
framework per worker would cost memory for nothing.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

log = logging.getLogger(__name__)

Check = Callable[[], Awaitable[Any]]
"""A check passes when it returns (any value) and fails when it raises or times out."""

CHECK_TIMEOUT_S = 2.0
READ_TIMEOUT_S = 5.0
MAX_REQUEST_BYTES = 8 * 1024


class CheckFailed(RuntimeError):
    """A check's own verdict (e.g. a stale heartbeat), as opposed to an error it hit."""


@dataclass
class Heartbeat:
    """The last time a loop made progress (monotonic seconds). A loop calls `beat()` after
    every step, failed or not: liveness asks "is the loop still turning?", not "did it
    succeed?" (a failing step is the dependency's problem, readiness reports that)."""

    name: str
    clock: Callable[[], float] = time.monotonic
    last: float = field(default=0.0)
    last_ok: float = field(default=0.0)

    def __post_init__(self) -> None:
        now = self.clock()
        self.last = self.last_ok = now

    def beat(self, ok: bool = True) -> None:
        now = self.clock()
        self.last = now
        if ok:
            self.last_ok = now

    def age(self) -> float:
        return self.clock() - self.last

    def ok_age(self) -> float:
        return self.clock() - self.last_ok


def heartbeat_check(beats: list[Heartbeat], max_age_s: float, *, ok_only: bool = False) -> Check:
    """A check that fails when any heartbeat is older than `max_age_s` (`ok_only`: the last
    *successful* step is)."""

    async def check() -> None:
        stale = [b.name for b in beats if (b.ok_age() if ok_only else b.age()) > max_age_s]
        if stale:
            raise CheckFailed("stale: " + ", ".join(stale))

    return check


def flag_check(name: str, alive: Callable[[], bool]) -> Check:
    """A check over a boolean fact of the process (e.g. a Temporal worker `is_running`)."""

    async def check() -> None:
        if not alive():
            raise CheckFailed(f"{name} is not running")

    return check


class Running(Protocol):
    """What a Temporal `Worker` offers: `is_running` while it polls its task queue."""

    @property
    def is_running(self) -> bool: ...

    @property
    def task_queue(self) -> str: ...


def workers_check(workers: Sequence[Running]) -> Check:
    """Liveness of a worker process: every Temporal worker in it still polls. A worker that
    died of a fatal error (it stops on its own) leaves the process idle forever: restart."""

    async def check() -> None:
        stopped = [w.task_queue for w in workers if not w.is_running]
        if stopped:
            raise CheckFailed("workers stopped: " + ", ".join(stopped))

    return check


def temporal_check(client: Client) -> Check:
    """Readiness: Temporal's frontend answers its gRPC health service (SERVING)."""

    async def check() -> None:
        serving = await client.service_client.check_health(
            timeout=dt.timedelta(seconds=CHECK_TIMEOUT_S)
        )
        if not serving:
            raise CheckFailed("temporal is not serving")

    return check


def postgres_check(engine: AsyncEngine) -> Check:
    """Readiness: one `SELECT 1` through the process's own pool."""

    async def check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return check


async def _run(name: str, check: Check) -> bool:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            await check()
    except Exception as exc:
        log.warning(
            "health check failed",
            extra={"check": name, "error_type": type(exc).__name__, "error": str(exc)},
        )
        return False
    return True


async def run_checks(checks: Mapping[str, Check]) -> dict[str, str]:
    results = await asyncio.gather(*(_run(n, c) for n, c in checks.items()))
    return {n: "ok" if ok else "fail" for n, ok in zip(checks, results, strict=True)}


class HealthServer:
    """`/livez` and `/readyz` on `host:port` until closed. Use as an async context manager.

    `port=0` asks the OS for a free port (tests); `bound_port` says which one."""

    def __init__(
        self,
        port: int,
        *,
        live: Mapping[str, Check],
        ready: Mapping[str, Check],
        host: str = "0.0.0.0",  # noqa: S104 - the kubelet probes the pod IP
        status: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.host, self.port = host, port
        self.live, self.ready = dict(live), dict(ready)
        # 6.2b: an optional `GET /status`, the process's own state as JSON (the Connect
        # watchdog's last observation). No secrets: the caller builds it from facts only.
        self.status = status
        self._server: asyncio.Server | None = None

    @property
    def bound_port(self) -> int:
        if self._server is None or not self._server.sockets:
            raise RuntimeError("the health server is not started")
        return int(self._server.sockets[0].getsockname()[1])

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle, self.host, self.port, limit=MAX_REQUEST_BYTES
        )
        log.info("health server started", extra={"port": self.bound_port})

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> HealthServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def evaluate(self, path: str) -> tuple[int, dict[str, Any]]:
        if path == "/livez":
            checks = self.live
        elif path == "/readyz":
            checks = {**self.live, **self.ready}
        elif path == "/status" and self.status is not None:
            return 200, dict(self.status())
        else:
            return 404, {"status": "not found"}
        results = await run_checks(checks)
        ok = all(v == "ok" for v in results.values())
        return (200 if ok else 503), {"status": "ok" if ok else "fail", "checks": results}

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, body, head = await self._answer(reader)
        except Exception:  # a broken client never takes the process down
            status, body, head = 400, {"status": "bad request"}, False
        payload = json.dumps(body).encode()
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed"}
        lines = [
            f"HTTP/1.1 {status} {reason.get(status, 'Service Unavailable')}",
            "Content-Type: application/json",
            f"Content-Length: {len(payload)}",
            "Cache-Control: no-store",
            "Connection: close",
        ]
        with suppress(ConnectionError):
            try:
                writer.write(
                    ("\r\n".join(lines) + "\r\n\r\n").encode() + (b"" if head else payload)
                )
                await writer.drain()
            finally:
                writer.close()
        with suppress(ConnectionError):
            await writer.wait_closed()

    async def _answer(self, reader: asyncio.StreamReader) -> tuple[int, dict[str, Any], bool]:
        async with asyncio.timeout(READ_TIMEOUT_S):
            head = await reader.readuntil(b"\r\n\r\n")
        if len(head) > MAX_REQUEST_BYTES:
            return 400, {"status": "bad request"}, False
        request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = request_line.split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
            return 400, {"status": "bad request"}, False
        method, target = parts[0], parts[1].split("?", 1)[0]
        if method not in ("GET", "HEAD"):
            return 405, {"status": "method not allowed"}, False
        status, body = await self.evaluate(target)
        return status, body, method == "HEAD"


async def maybe_serve(
    port: int,
    *,
    live: Mapping[str, Check],
    ready: Mapping[str, Check],
    status: Callable[[], Mapping[str, Any]] | None = None,
) -> HealthServer | None:
    """Start a health server when `port` is set (HEALTH_PORT > 0); None when it is off."""
    if port <= 0:
        return None
    server = HealthServer(port, live=live, ready=ready, status=status)
    await server.start()
    return server
