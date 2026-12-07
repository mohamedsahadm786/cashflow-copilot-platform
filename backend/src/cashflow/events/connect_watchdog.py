"""The Kafka Connect watchdog: CDC liveness that Connect's own probe can't see (6.2b, ADR-038).

    python -m cashflow.events.connect_watchdog        (a Deployment in the `kafka` namespace)

**Why it exists (incident-001, action 6).** After a broker kill, Kafka Connect revoked the
Debezium task, couldn't stop it, and left the connector `UNASSIGNED` (its task still said
`RUNNING`) with the replication slot inactive: no event reached Kafka until a person
restarted Connect (2 of 4 kills). A REST restart didn't help; a process restart did. Connect's
liveness probe (Strimzi: `GET /` on the REST port) still answered 200 all along, so Kubernetes
saw nothing wrong. Strimzi's `autoRestart` restarts a connector or task in `FAILED` state, not
an `UNASSIGNED` one.

**What it watches**, every `INTERVAL_S` (10 s):
1. Connect's REST status of the connector (`/connectors/<name>/status`): the connector and
   every task must be `RUNNING`;
2. the replication slot in Postgres (`pg_replication_slots`): it exists, is `active`, is not
   `lost`, and holds less than `MAX_RETAINED_MB` of WAL. The slot is the truth the incident
   taught us to trust: Connect's status API showed the task `RUNNING` while the slot was idle.

**What it does.** Unhealthy for `GRACE_S` (90 s: a broker restart or a Connect rebalance
heals itself well inside it; the 5.5 drill's self-recoveries took ≤ 44 s) → it deletes the
Connect pod(s) (`CONNECT_PODS`; the StrimziPodSet recreates them; the slot and the stored
offsets resume where they were, so nothing is lost or doubled). Then a cooldown
(`COOLDOWN_S`, 300 s) before it may restart again. A connector in `FAILED` is Strimzi's
`autoRestart`'s first (it restarts the connector + tasks in place); the watchdog only steps in
when that hasn't helped within `FAILED_GRACE_S` (600 s). A `lost` slot is never "fixed" by a
restart (the WAL is gone): it is reported for a person (runbook events-kafka.md §5,
`make outbox-backfill`).

**How you see it:** every observation is logged (`cdc unhealthy` / `cdc healthy again` /
`restarting kafka connect`); `/readyz` is 503 while CDC is unhealthy (the pod shows 0/1:
`kubectl -n kafka get pods`); `/status` is the last observation as JSON; `/livez` = the loop
turns. `python -m cashflow.ops.checks cdc` reads the same slot facts from the app's side.

**Least privilege.** Kubernetes: `get` + `delete` on the named Connect pods only (a Role with
`resourceNames`). Postgres: the Debezium login reading `pg_replication_slots` (a catalog view
every role may read). Settings come from the environment, not `cashflow.config.Settings`: this
process needs none of the app's secrets.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import signal
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from cashflow.observability.health import CheckFailed, Heartbeat, heartbeat_check, maybe_serve
from cashflow.observability.logs import configure_logging

log = logging.getLogger(__name__)

HTTP_TIMEOUT_S = 5.0
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
SLOT_SQL = (
    "SELECT active, wal_status, "
    "pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint AS retained "
    "FROM pg_replication_slots WHERE slot_name = %s"
)


# ------------------------------------------------------------------ facts
@dataclass(frozen=True)
class ConnectorFacts:
    reachable: bool
    connector: str | None = None  # RUNNING | PAUSED | STOPPED | FAILED | UNASSIGNED; None = absent
    tasks: tuple[str, ...] = ()


@dataclass(frozen=True)
class SlotFacts:
    reachable: bool
    exists: bool = False
    active: bool = False
    wal_status: str | None = None  # reserved | extended | unreserved | lost
    retained_bytes: int | None = None


def parse_connector_status(body: Mapping[str, Any]) -> ConnectorFacts:
    """Kafka Connect's `GET /connectors/<name>/status` body."""
    tasks = tuple(str(t.get("state", "UNKNOWN")) for t in body.get("tasks") or [])
    return ConnectorFacts(True, str((body.get("connector") or {}).get("state", "UNKNOWN")), tasks)


def slot_from_row(row: tuple[Any, ...] | None) -> SlotFacts:
    if row is None:
        return SlotFacts(reachable=True, exists=False)
    active, wal_status, retained = row
    return SlotFacts(
        True, True, bool(active), wal_status, None if retained is None else int(retained)
    )


def slot_problems(slot: SlotFacts, max_retained_mb: float) -> list[str]:
    """What is wrong with the replication slot ([] = fine). Shared with `ops.checks cdc`."""
    if not slot.reachable:
        return ["postgres unreachable (slot unknown)"]
    if not slot.exists:
        return ["replication slot missing"]
    problems = []
    if slot.wal_status == "lost":
        problems.append("replication slot lost (WAL removed past max_slot_wal_keep_size)")
    if not slot.active:
        problems.append("replication slot inactive (no Debezium reading it)")
    if slot.retained_bytes is not None and slot.retained_bytes > max_retained_mb * 1024 * 1024:
        problems.append(f"replication slot retains {slot.retained_bytes / 1048576:.0f} MB")
    return problems


def connector_problems(c: ConnectorFacts) -> list[str]:
    if not c.reachable:
        return ["kafka connect REST unreachable"]
    if c.connector is None:
        return ["connector not registered"]
    problems = []
    if c.connector != "RUNNING":
        problems.append(f"connector {c.connector}")
    if not c.tasks:
        problems.append("connector has no task")
    problems += [f"task {i} {s}" for i, s in enumerate(c.tasks) if s != "RUNNING"]
    return problems


@dataclass(frozen=True)
class Observation:
    at: str
    connector: ConnectorFacts
    slot: SlotFacts
    problems: tuple[str, ...]

    @property
    def healthy(self) -> bool:
        return not self.problems

    @property
    def failed(self) -> bool:
        """A FAILED connector or task: Strimzi's autoRestart acts first."""
        return self.connector.connector == "FAILED" or "FAILED" in self.connector.tasks

    @property
    def slot_lost(self) -> bool:
        return self.slot.wal_status == "lost"


def observe(connector: ConnectorFacts, slot: SlotFacts, max_retained_mb: float) -> Observation:
    problems = connector_problems(connector) + slot_problems(slot, max_retained_mb)
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    return Observation(now, connector, slot, tuple(problems))


# ------------------------------------------------------------------ the decision
class Action(StrEnum):
    NONE = "none"
    RESTART = "restart"


@dataclass
class Policy:
    """When an unhealthy CDC road earns a Connect restart (pure; unit-tested)."""

    grace_s: float = 90.0
    failed_grace_s: float = 600.0
    cooldown_s: float = 300.0
    unhealthy_since: float | None = None
    last_restart: float | None = None
    restarts: int = 0

    def decide(self, obs: Observation, now: float) -> Action:
        if obs.healthy:
            self.unhealthy_since = None
            return Action.NONE
        if self.unhealthy_since is None:
            self.unhealthy_since = now
        if obs.slot_lost:
            return Action.NONE  # a restart can't bring WAL back: a person + backfill (§5)
        grace = self.failed_grace_s if obs.failed else self.grace_s
        if now - self.unhealthy_since < grace:
            return Action.NONE
        if self.last_restart is not None and now - self.last_restart < self.cooldown_s:
            return Action.NONE
        return Action.RESTART

    def restarted(self, now: float) -> None:
        self.last_restart = now
        self.restarts += 1
        self.unhealthy_since = now  # a fresh grace for the new pod to come up

    def unhealthy_for(self, now: float) -> float:
        return 0.0 if self.unhealthy_since is None else now - self.unhealthy_since


# ------------------------------------------------------------------ the outside world
@dataclass(frozen=True)
class Config:
    connect_url: str
    connector: str
    slot: str
    pods: tuple[str, ...]
    namespace: str
    interval_s: float = 10.0
    grace_s: float = 90.0
    failed_grace_s: float = 600.0
    cooldown_s: float = 300.0
    max_retained_mb: float = 512.0
    health_port: int = 0
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        missing = [k for k in ("CONNECT_URL", "CONNECT_PODS", "POD_NAMESPACE") if not env.get(k)]
        if missing:
            raise ValueError("missing settings: " + ", ".join(missing))
        return cls(
            connect_url=env["CONNECT_URL"].rstrip("/"),
            connector=env.get("CONNECTOR_NAME", "cashflow-outbox"),
            slot=env.get("SLOT_NAME", "cashflow_outbox"),
            pods=tuple(p.strip() for p in env["CONNECT_PODS"].split(",") if p.strip()),
            namespace=env["POD_NAMESPACE"],
            interval_s=float(env.get("INTERVAL_S", 10)),
            grace_s=float(env.get("GRACE_S", 90)),
            failed_grace_s=float(env.get("FAILED_GRACE_S", 600)),
            cooldown_s=float(env.get("COOLDOWN_S", 300)),
            max_retained_mb=float(env.get("MAX_RETAINED_MB", 512)),
            health_port=int(env.get("HEALTH_PORT", 0)),
            log_level=env.get("LOG_LEVEL", "INFO"),
        )


def read_connector(cfg: Config) -> ConnectorFacts:
    url = f"{cfg.connect_url}/connectors/{cfg.connector}/status"
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_S) as r:  # noqa: S310 - our URL
            return parse_connector_status(json.loads(r.read()))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return ConnectorFacts(reachable=True, connector=None)
        return ConnectorFacts(reachable=False)
    except (OSError, ValueError):
        return ConnectorFacts(reachable=False)


def read_slot(slot: str) -> SlotFacts:
    """libpq takes the connection from PGHOST / PGPORT / PGDATABASE / PGUSER / PGPASSWORD /
    PGSSLMODE (the chart sets them; the password from a Secret)."""
    import psycopg

    try:
        with psycopg.connect("", connect_timeout=5, autocommit=True) as conn:
            row = conn.execute(SLOT_SQL, (slot,)).fetchone()
    except psycopg.Error:
        return SlotFacts(reachable=False)
    return slot_from_row(row)


def delete_pod(namespace: str, pod: str) -> int:
    """DELETE the pod through the in-cluster API (the ServiceAccount's own token). 200/202 =
    deleting, 404 = already gone (both fine)."""
    token = (SA_DIR / "token").read_text(encoding="ascii").strip()
    ctx = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt"))
    host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    request = urllib.request.Request(
        f"https://{host}:{port}/api/v1/namespaces/{namespace}/pods/{pod}",
        method="DELETE",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S, context=ctx) as r:  # noqa: S310
            return int(r.status)
    except urllib.error.HTTPError as exc:
        return exc.code


@dataclass
class Watchdog:
    cfg: Config
    read_connector: Callable[[Config], ConnectorFacts] = read_connector
    read_slot: Callable[[str], SlotFacts] = read_slot
    delete_pod: Callable[[str, str], int] = delete_pod
    clock: Callable[[], float] = time.monotonic
    policy: Policy = field(init=False)
    last: Observation | None = None

    def __post_init__(self) -> None:
        self.policy = Policy(self.cfg.grace_s, self.cfg.failed_grace_s, self.cfg.cooldown_s)

    async def step(self) -> Observation:
        connector, slot = await asyncio.gather(
            asyncio.to_thread(self.read_connector, self.cfg),
            asyncio.to_thread(self.read_slot, self.cfg.slot),
        )
        obs = observe(connector, slot, self.cfg.max_retained_mb)
        was_healthy = self.last is None or self.last.healthy
        self.last = obs
        now = self.clock()
        action = self.policy.decide(obs, now)
        if not obs.healthy:
            log.warning(
                "cdc unhealthy",
                extra={
                    "problems": list(obs.problems),
                    "unhealthy_s": round(self.policy.unhealthy_for(now), 1),
                    "connector_state": obs.connector.connector,
                    "task_states": list(obs.connector.tasks),
                    "slot_active": obs.slot.active,
                    "slot_wal_status": obs.slot.wal_status,
                },
            )
        elif not was_healthy:
            log.info("cdc healthy again", extra={"restarts": self.policy.restarts})
        if action is Action.RESTART:
            await self.restart(obs, now)
        return obs

    async def restart(self, obs: Observation, now: float) -> None:
        log.error(
            "restarting kafka connect",
            extra={
                "problems": list(obs.problems),
                "unhealthy_s": round(self.policy.unhealthy_for(now), 1),
                "pods": list(self.cfg.pods),
            },
        )
        for pod in self.cfg.pods:
            code = await asyncio.to_thread(self.delete_pod, self.cfg.namespace, pod)
            if code not in (200, 202, 404):
                log.error("could not delete the connect pod", extra={"pod": pod, "status": code})
        self.policy.restarted(now)

    def status(self) -> dict[str, Any]:
        now = self.clock()
        last = self.last
        return {
            "healthy": bool(last and last.healthy),
            "observed_at": last.at if last else None,
            "problems": list(last.problems) if last else ["no observation yet"],
            "connector": asdict(last.connector) if last else None,
            "slot": asdict(last.slot) if last else None,
            "unhealthy_s": round(self.policy.unhealthy_for(now), 1),
            "restarts": self.policy.restarts,
        }


async def run(cfg: Config, stop: asyncio.Event) -> None:
    dog = Watchdog(cfg)
    beat = Heartbeat("watchdog loop")

    async def cdc_healthy() -> None:
        if dog.last is None or not dog.last.healthy:
            raise CheckFailed("cdc unhealthy")

    health = await maybe_serve(
        cfg.health_port,
        live={"loop": heartbeat_check([beat], max_age_s=cfg.interval_s * 3 + 2 * HTTP_TIMEOUT_S)},
        ready={"cdc": cdc_healthy},
        status=dog.status,
    )
    log.info(
        "connect watchdog started",
        extra={"connector": cfg.connector, "slot": cfg.slot, "pods": list(cfg.pods)},
    )
    try:
        while not stop.is_set():
            try:
                await dog.step()
                beat.beat(True)
            except Exception:  # never die on one bad observation; liveness shows a stuck loop
                log.exception("watchdog step failed")
                beat.beat(False)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), cfg.interval_s)
    finally:
        if health is not None:
            await health.close()
        log.info("connect watchdog stopped")


def main() -> None:
    try:
        cfg = Config.from_env(os.environ)
    except ValueError as exc:
        sys.exit(f"connect watchdog: {exc}")
    configure_logging(cfg.log_level, "connect-watchdog")
    stop = asyncio.Event()

    async def go() -> None:
        loop = asyncio.get_running_loop()
        for name in ("SIGTERM", "SIGINT"):
            with suppress(AttributeError, ValueError, NotImplementedError, OSError):
                loop.add_signal_handler(getattr(signal, name), stop.set)
        await run(cfg, stop)

    with suppress(KeyboardInterrupt):
        asyncio.run(go())


if __name__ == "__main__":
    main()
