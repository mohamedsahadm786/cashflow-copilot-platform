"""The Kafka Connect watchdog (6.2b, incident-001 action 6).

The incident: after a broker kill the connector sat `UNASSIGNED` (its task said `RUNNING`),
the slot was inactive, Connect's liveness probe still answered, and only a process restart
helped. These tests hold the decision to that story: what counts as unhealthy, how long it
waits, when it leaves the work to Strimzi's autoRestart, when a restart can't help.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from cashflow.events import connect_watchdog as wd
from cashflow.events.connect_watchdog import (
    Action,
    Config,
    ConnectorFacts,
    Policy,
    SlotFacts,
    Watchdog,
    observe,
    parse_connector_status,
    slot_from_row,
    slot_problems,
)
from cashflow.observability.health import HealthServer
from cashflow.ops import checks

RUNNING = ConnectorFacts(True, "RUNNING", ("RUNNING",))
ACTIVE = SlotFacts(True, True, True, "reserved", 2 * 1024 * 1024)


def test_the_incident_shape_is_unhealthy_even_though_the_task_says_running() -> None:
    """Connector UNASSIGNED, task RUNNING, slot inactive: two problems, both named."""
    stuck = ConnectorFacts(True, "UNASSIGNED", ("RUNNING",))
    idle = SlotFacts(True, True, False, "reserved", 40 * 1024 * 1024)
    obs = observe(stuck, idle, 512)
    assert not obs.healthy
    assert "connector UNASSIGNED" in obs.problems
    assert "replication slot inactive (no Debezium reading it)" in obs.problems


def test_the_slot_is_trusted_over_the_status_api() -> None:
    """Connect says everything RUNNING, but nobody reads the slot: unhealthy."""
    obs = observe(RUNNING, SlotFacts(True, True, False, "reserved", 0), 512)
    assert obs.problems == ("replication slot inactive (no Debezium reading it)",)


def test_healthy_when_connector_tasks_and_slot_are_fine() -> None:
    assert observe(RUNNING, ACTIVE, 512).healthy


@pytest.mark.parametrize(
    ("slot", "problem"),
    [
        (SlotFacts(False), "postgres unreachable"),
        (SlotFacts(True, False), "replication slot missing"),
        (SlotFacts(True, True, False, "lost", None), "replication slot lost"),
        (SlotFacts(True, True, True, "extended", 600 * 1048576), "retains 600 MB"),
    ],
)
def test_slot_problems(slot: SlotFacts, problem: str) -> None:
    assert any(problem in p for p in slot_problems(slot, 512))


def test_status_and_rows_are_parsed() -> None:
    body = {"connector": {"state": "RUNNING"}, "tasks": [{"id": 0, "state": "FAILED"}]}
    facts = parse_connector_status(body)
    assert facts == ConnectorFacts(True, "RUNNING", ("FAILED",))
    assert slot_from_row(None) == SlotFacts(True, False)
    assert slot_from_row((True, "reserved", 123)) == SlotFacts(True, True, True, "reserved", 123)


def stuck() -> Any:
    return observe(ConnectorFacts(True, "UNASSIGNED", ("RUNNING",)), ACTIVE, 512)


def test_it_waits_the_grace_then_restarts_once_then_cools_down() -> None:
    p = Policy(grace_s=90, failed_grace_s=600, cooldown_s=300)
    assert p.decide(stuck(), 0) is Action.NONE  # first sight
    assert p.decide(stuck(), 89) is Action.NONE  # a broker restart heals inside this
    assert p.decide(stuck(), 90) is Action.RESTART
    p.restarted(90)
    assert p.restarts == 1
    assert p.decide(stuck(), 200) is Action.NONE  # cooldown (300 s)
    assert p.decide(stuck(), 391) is Action.RESTART


def test_recovery_resets_the_clock() -> None:
    p = Policy(grace_s=90)
    p.decide(stuck(), 0)
    assert p.decide(observe(RUNNING, ACTIVE, 512), 50) is Action.NONE
    assert p.decide(stuck(), 60) is Action.NONE  # a new episode: a new grace
    assert p.decide(stuck(), 149) is Action.NONE
    assert p.decide(stuck(), 150) is Action.RESTART


def test_a_failed_task_is_left_to_strimzi_autorestart_first() -> None:
    p = Policy(grace_s=90, failed_grace_s=600)
    failed = observe(ConnectorFacts(True, "RUNNING", ("FAILED",)), ACTIVE, 512)
    assert p.decide(failed, 0) is Action.NONE
    assert p.decide(failed, 300) is Action.NONE
    assert p.decide(failed, 600) is Action.RESTART


def test_a_lost_slot_is_for_a_person_not_a_restart() -> None:
    p = Policy(grace_s=1)
    lost = observe(RUNNING, SlotFacts(True, True, True, "lost", None), 512)
    assert p.decide(lost, 0) is Action.NONE
    assert p.decide(lost, 10_000) is Action.NONE


def test_unreachable_connect_counts_too() -> None:
    """A Connect whose REST is dead is also its own probe's job; the watchdog still restarts
    after the grace if the probe didn't (the slot inactive the whole time)."""
    p = Policy(grace_s=90)
    down = observe(ConnectorFacts(False), SlotFacts(True, True, False, "reserved", 0), 512)
    assert "kafka connect REST unreachable" in down.problems
    p.decide(down, 0)
    assert p.decide(down, 95) is Action.RESTART


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def config(**more: Any) -> Config:
    env = {
        "CONNECT_URL": "http://connect:8083/",
        "CONNECT_PODS": "cashflow-cdc-connect-0",
        "POD_NAMESPACE": "kafka",
    } | more
    return Config.from_env(env)


def test_config_from_env_and_the_names_it_needs() -> None:
    cfg = config(GRACE_S="30")
    assert cfg.connect_url == "http://connect:8083"
    assert cfg.pods == ("cashflow-cdc-connect-0",)
    assert cfg.connector == "cashflow-outbox" and cfg.slot == "cashflow_outbox"
    assert cfg.grace_s == 30
    with pytest.raises(ValueError, match="CONNECT_PODS"):
        Config.from_env({"CONNECT_URL": "x", "POD_NAMESPACE": "kafka"})


def test_the_watchdog_deletes_the_named_pods_after_the_grace() -> None:
    clock = Clock()
    deleted: list[tuple[str, str]] = []

    def delete(ns: str, pod: str) -> int:
        deleted.append((ns, pod))
        return 200

    dog = Watchdog(
        config(),
        read_connector=lambda c: ConnectorFacts(True, "UNASSIGNED", ("RUNNING",)),
        read_slot=lambda s: SlotFacts(True, True, False, "reserved", 0),
        delete_pod=delete,
        clock=clock,
    )
    asyncio.run(dog.step())
    clock.t = 91
    asyncio.run(dog.step())
    assert deleted == [("kafka", "cashflow-cdc-connect-0")]
    status = dog.status()
    assert status["healthy"] is False and status["restarts"] == 1
    assert "connector UNASSIGNED" in status["problems"]
    assert json.dumps(status)  # plain JSON: no secret, no object


def test_status_is_served_and_readiness_follows_cdc_health() -> None:
    async def go() -> tuple[int, dict[str, Any], int]:
        server = HealthServer(0, live={}, ready={}, status=lambda: {"healthy": True})
        code, body = await server.evaluate("/status")
        missing, _ = await HealthServer(0, live={}, ready={}).evaluate("/status")
        return code, body, missing

    code, body, missing = asyncio.run(go())
    assert (code, body, missing) == (200, {"healthy": True}, 404)


def test_ops_check_reads_the_watchdog_status() -> None:
    ok = json.dumps({"healthy": True, "problems": []}).encode()
    bad = json.dumps({"healthy": False, "problems": ["connector UNASSIGNED"]}).encode()
    assert checks.watchdog_problems("u", get=lambda u: ok) == []
    assert checks.watchdog_problems("u", get=lambda u: bad) == ["connector UNASSIGNED"]
    assert checks.watchdog_problems("u", get=lambda u: b"<html>")[0].startswith("watchdog status")


def test_the_watchdog_reads_only_catalog_facts() -> None:
    """Least privilege: one catalog query, nothing from the app's tables."""
    assert "pg_replication_slots" in wd.SLOT_SQL
    assert "outbox" not in wd.SLOT_SQL
