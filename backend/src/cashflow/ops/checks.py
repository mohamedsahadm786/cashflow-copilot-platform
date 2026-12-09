"""Deployment checks run inside the cluster (6.2: `helm test` pods, the k3d proof).

    python -m cashflow.ops.checks http http://api:8000/healthz=200 \
        "http://web:8080/api/v1/me=401:application/problem+json"
    python -m cashflow.ops.checks pollers wf:workflow io:activity [--wait 90]
    python -m cashflow.ops.checks migrations [--wait 30]
    python -m cashflow.ops.checks cdc [--slot cashflow_outbox] [--max-retained-mb 512]
        [--status-url http://cashflow-connect-watchdog.kafka.svc:8090/status] [--wait 120]

Each prints one line per check (PASS / FAIL) and exits 0 only when every check passes. They
read only what they need from the environment, never the full app settings: a test pod
gets no secret it doesn't use (`pollers` needs TEMPORAL_ADDRESS; `migrations` needs
DATABASE_URL, the app role, which may read `alembic_version` but change nothing).

- `http`: URL=STATUS[:CONTENT_TYPE_PREFIX]; no redirects followed, 5 s per request.
- `pollers`: QUEUE:TYPE (TYPE = workflow | activity); Temporal's DescribeTaskQueue must list
  at least one poller seen in the last minutes, i.e. a worker is really polling.
- `migrations`: the database's `alembic_version` equals the head of the migrations shipped
  in this image: the app never runs against an un-migrated (or newer) schema.
- `cdc` (6.2b, incident-001 action 6): the Debezium replication slot, from the app's side
  (DATABASE_URL; `pg_replication_slots` is a catalog view any role may read): it exists, is
  `active`, isn't `lost`, holds less than `--max-retained-mb` of WAL. With `--status-url`
  also the Connect watchdog's last observation (connector + every task RUNNING).
`--wait` retries a failing check for up to that many seconds (a rollout may still settle).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

HTTP_TIMEOUT_S = 5.0
RETRY_PAUSE_S = 3.0


@dataclass(frozen=True)
class HttpExpectation:
    url: str
    status: int
    content_type: str | None = None


def parse_http_spec(spec: str) -> HttpExpectation:
    """`URL=STATUS[:CONTENT_TYPE]`, split at the last `=` (URLs may hold `=` in a query)."""
    url, sep, rest = spec.rpartition("=")
    if not sep or not url:
        raise ValueError(f"expected URL=STATUS[:CONTENT_TYPE], got {spec!r}")
    status_text, _, content_type = rest.partition(":")
    if not status_text.isdigit():
        raise ValueError(f"the status in {spec!r} is not a number")
    return HttpExpectation(url, int(status_text), content_type or None)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def fetch(url: str) -> tuple[int, str]:
    """(status, content type) of a GET, without following redirects."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "cashflow-checks"})  # noqa: S310
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_S) as response:
            return response.status, response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", "")


def check_http(expect: HttpExpectation, get: Callable[[str], tuple[int, str]] = fetch) -> str:
    """'' when the answer matches, else what was wrong."""
    try:
        status, content_type = get(expect.url)
    except (OSError, urllib.error.URLError) as exc:
        return f"no answer ({type(exc).__name__})"
    if status != expect.status:
        return f"status {status}, expected {expect.status}"
    if expect.content_type and not content_type.startswith(expect.content_type):
        return f"content type {content_type!r}, expected {expect.content_type}"
    return ""


QUEUE_TYPES = ("workflow", "activity")


def parse_queue_spec(spec: str) -> tuple[str, str]:
    queue, _, kind = spec.partition(":")
    if not queue or kind not in QUEUE_TYPES:
        raise ValueError(f"expected QUEUE:workflow or QUEUE:activity, got {spec!r}")
    return queue, kind


async def count_pollers(address: str, namespace: str, queue: str, kind: str) -> int:
    from temporalio.api.enums.v1 import TaskQueueKind, TaskQueueType
    from temporalio.api.taskqueue.v1 import TaskQueue
    from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
    from temporalio.client import Client

    client = await Client.connect(address, namespace=namespace)
    request = DescribeTaskQueueRequest(
        namespace=namespace,
        task_queue=TaskQueue(name=queue, kind=TaskQueueKind.TASK_QUEUE_KIND_NORMAL),
        task_queue_type=(
            TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW
            if kind == "workflow"
            else TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY
        ),
    )
    response = await client.workflow_service.describe_task_queue(request)
    return len(response.pollers)


async def database_revision(database_url: str) -> str | None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(database_url, pool_size=1, connect_args={"timeout": 5})
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()
    finally:
        await engine.dispose()
    if len(rows) != 1:
        return None
    return str(rows[0][0])


def code_heads() -> list[str]:
    """The head revision(s) of the migrations packaged with this code."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", "cashflow.db:migrations")
    return list(ScriptDirectory.from_config(config).get_heads())


async def retry(
    name: str, attempt: Callable[[], Awaitable[str]], wait_s: float, clock: Callable[[], float]
) -> bool:
    """Run `attempt` ('' = pass, else the reason) until it passes or `wait_s` is over."""
    deadline = clock() + wait_s
    while True:
        try:
            problem = await attempt()
        except Exception as exc:  # a dependency not reachable yet: retry, report the type
            problem = f"error ({type(exc).__name__})"
        if not problem:
            report(True, name)
            return True
        if clock() >= deadline:
            report(False, name, problem)
            return False
        await asyncio.sleep(RETRY_PAUSE_S)


def report(ok: bool, what: str, detail: str = "") -> None:
    line = f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  ({detail})" if detail else "")
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        sys.exit(f"{name} is not set")
    return value


async def run_http(specs: Sequence[str], wait_s: float, clock: Callable[[], float]) -> bool:
    expectations = [parse_http_spec(s) for s in specs]
    results = []
    for e in expectations:

        async def attempt(e: HttpExpectation = e) -> str:
            return await asyncio.to_thread(check_http, e)

        label = f"GET {e.url} -> {e.status}" + (f" {e.content_type}" if e.content_type else "")
        results.append(await retry(label, attempt, wait_s, clock))
    return all(results)


async def run_pollers(specs: Sequence[str], wait_s: float, clock: Callable[[], float]) -> bool:
    address = required_env("TEMPORAL_ADDRESS")
    namespace = os.environ.get("TEMPORAL_NAMESPACE", "default")
    results = []
    for queue, kind in (parse_queue_spec(s) for s in specs):

        async def attempt(queue: str = queue, kind: str = kind) -> str:
            n = await count_pollers(address, namespace, queue, kind)
            return "" if n > 0 else "no poller"

        results.append(await retry(f"{kind} pollers on task queue {queue}", attempt, wait_s, clock))
    return all(results)


async def run_migrations(wait_s: float, clock: Callable[[], float]) -> bool:
    url = required_env("DATABASE_URL")
    heads = code_heads()

    async def attempt() -> str:
        if len(heads) != 1:
            return f"the code has {len(heads)} migration heads, expected 1"
        current = await database_revision(url)
        return "" if current == heads[0] else f"database at {current}, code head {heads[0]}"

    return await retry(f"migrations at head ({', '.join(heads)})", attempt, wait_s, clock)


async def slot_facts(database_url: str, slot: str) -> Any:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from cashflow.events.connect_watchdog import slot_from_row

    sql = text(
        "SELECT active, wal_status,"
        " pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint"
        " FROM pg_replication_slots WHERE slot_name = :s"
    )
    engine = create_async_engine(database_url, pool_size=1, connect_args={"timeout": 5})
    try:
        async with engine.connect() as conn:
            row = (await conn.execute(sql, {"s": slot})).first()
    finally:
        await engine.dispose()
    return slot_from_row(None if row is None else tuple(row))


def watchdog_problems(url: str, get: Callable[[str], bytes] | None = None) -> list[str]:
    """The watchdog's `/status` (connector + tasks + slot as it last saw them)."""
    import json

    def fetch_body(u: str) -> bytes:
        with urllib.request.urlopen(u, timeout=HTTP_TIMEOUT_S) as r:  # noqa: S310 - our URL
            return bytes(r.read())

    try:
        body = json.loads((get or fetch_body)(url))
    except (OSError, ValueError) as exc:
        return [f"watchdog status unreadable ({type(exc).__name__})"]
    return [] if body.get("healthy") else [str(p) for p in body.get("problems") or ["unhealthy"]]


async def run_cdc(
    slot: str,
    max_retained_mb: float,
    status_url: str | None,
    wait_s: float,
    clock: Callable[[], float],
) -> bool:
    from cashflow.events.connect_watchdog import slot_problems

    url = required_env("DATABASE_URL")

    async def slot_attempt() -> str:
        return "; ".join(slot_problems(await slot_facts(url, slot), max_retained_mb))

    ok = await retry(
        f"replication slot {slot} active, not lost, < {max_retained_mb:g} MB",
        slot_attempt,
        wait_s,
        clock,
    )
    if status_url:

        async def watchdog_attempt() -> str:
            return "; ".join(await asyncio.to_thread(watchdog_problems, status_url))

        ok = (
            await retry(
                "connector and every task RUNNING (watchdog)", watchdog_attempt, wait_s, clock
            )
            and ok
        )
    return ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cashflow.ops.checks", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("http", "pollers", "migrations", "cdc"):
        p = sub.add_parser(name)
        p.add_argument("--wait", type=float, default=0.0, help="retry for up to N seconds")
        if name in ("http", "pollers"):
            p.add_argument("specs", nargs="+")
        if name == "cdc":
            p.add_argument("--slot", default="cashflow_outbox")
            p.add_argument("--max-retained-mb", type=float, default=512.0)
            p.add_argument("--status-url", default=None)
    args = parser.parse_args(argv)
    clock = time.monotonic
    try:
        if args.command == "http":
            ok = asyncio.run(run_http(args.specs, args.wait, clock))
        elif args.command == "pollers":
            ok = asyncio.run(run_pollers(args.specs, args.wait, clock))
        elif args.command == "cdc":
            ok = asyncio.run(
                run_cdc(args.slot, args.max_retained_mb, args.status_url, args.wait, clock)
            )
        else:
            ok = asyncio.run(run_migrations(args.wait, clock))
    except ValueError as exc:
        parser.error(str(exc))
    return 0 if ok else 1


if __name__ == "__main__":
    # A probe must end when its verdict is printed. The Temporal client's Rust runtime keeps
    # threads that can block interpreter shutdown: `helm test` saw the pollers pod print all
    # three PASS lines and then hang until the 5-minute timeout (6.4 CI, 9 Dec), and the image
    # smoke test hit the same hang (#102). So flush and leave without interpreter teardown.
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
