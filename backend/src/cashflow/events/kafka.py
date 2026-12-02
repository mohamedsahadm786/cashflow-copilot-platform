"""Kafka mode (`EVENTS_BACKEND=kafka`, ADR-033, BLUEPRINT 10.4): Debezium publishes the outbox.

    make debezium-register        create or update the connector from its JSON (idempotent)
    make kafka-topics             the topics and their partitions
    make kafka-tail TOPIC=…       print a topic's messages: partition, offset, headers, key, value

**The road of one event:** the domain change and its `outbox` row commit together (ADR-006)
→ Postgres writes the INSERT to the WAL → the replication slot `cashflow_outbox` keeps it until
Debezium confirms it → Debezium's **outbox event router** turns the row into one Kafka message:

    topic    cashflow.<aggregate_type>        e.g. cashflow.invoice, cashflow.dispute
    key      partition_key = "{tenant}:{aggregate id}"  (one item → one partition → in order)
    headers  id (= event_id), tenant_id, event_type, schema_version
    value    {event_id, event_type, schema_version, tenant_id, occurred_at, partition_key,
              aggregate_type, aggregate_id, payload}  (the envelope of BLUEPRINT 10.1)

The connector's settings live in `deploy/compose/debezium/cashflow-outbox.json` (versioned);
its password is `${env:CASHFLOW_DEBEZIUM_PASSWORD}`, resolved inside the Connect container,
so no secret travels through this script or the REST API. `check_connector` is what the unit
tests and `register` hold it to: the router's fields must be real outbox columns.

The tools that read Kafka run in a throwaway `apache/kafka` container on the Compose network
(no Kafka client installed on the laptop, no extra Python dependency); the consumers of 5.3
choose their client with their own ADR.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cashflow.config import EventsBackend, Settings, load_settings
from cashflow.db.models.ledger import Outbox

REPO_ROOT = Path(__file__).resolve().parents[4]
CONNECTOR_FILE = REPO_ROOT / "deploy" / "compose" / "debezium" / "cashflow-outbox.json"
KAFKA_IMAGE = "apache/kafka:4.3.2"  # the broker's image: its CLI tools match it
NETWORK = "cashflow_default"  # the Compose project's network
BOOTSTRAP_INSIDE = "kafka:19092"  # the broker's listener for containers
TOPIC_PREFIX = "cashflow."
PUBLICATION = "cashflow_outbox"  # migration 0026
SLOT = "cashflow_outbox"
ENVELOPE = (
    "event_id",
    "event_type",
    "schema_version",
    "tenant_id",
    "occurred_at",
    "partition_key",
    "aggregate_type",
    "aggregate_id",
)
HEADERS = ("id", "tenant_id", "event_type", "schema_version")
ROUTER = "transforms.outbox."


def topic_for(aggregate_type: str) -> str:
    """One topic per aggregate type: every event about one item stays in one ordered log."""
    return f"{TOPIC_PREFIX}{aggregate_type}"


def load_connector(path: Path = CONNECTOR_FILE) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _placements(config: dict[str, str]) -> list[tuple[str, str, str]]:
    """`column:placement:alias,…` → [(column, placement, alias)]."""
    out = []
    for item in config[f"{ROUTER}table.fields.additional.placement"].split(","):
        column, placement, alias = [*item.split(":"), ""][:3]
        out.append((column, placement, alias or column))
    return out


def check_connector(connector: dict[str, Any]) -> list[str]:
    """What must hold for our outbox and our rules; [] = fine."""
    c: dict[str, str] = connector["config"]
    columns = set(Outbox.__table__.columns.keys())
    problems: list[str] = []

    def want(key: str, value: str) -> None:
        if c.get(key) != value:
            problems.append(f"{key} = {c.get(key)!r}, expected {value!r}")

    want("connector.class", "io.debezium.connector.postgresql.PostgresConnector")
    want("plugin.name", "pgoutput")
    want("publication.name", PUBLICATION)
    want("publication.autocreate.mode", "disabled")  # least privilege: migration 0026 owns it
    want("slot.name", SLOT)
    want("table.include.list", "public.outbox")
    want("snapshot.mode", "no_data")  # the outbox's history is not re-published
    want("database.user", "cashflow_debezium")
    want("tasks.max", "1")
    want(f"{ROUTER}type", "io.debezium.transforms.outbox.EventRouter")
    want(f"{ROUTER}table.expand.json.payload", "true")  # payload is JSONB: emit real JSON
    # Keep a null field as null (the default drops it: found by the 5.2 proof, `needs_role`).
    want(f"{ROUTER}table.json.payload.null.behavior", "optional_bytes")
    want(f"{ROUTER}route.topic.replacement", TOPIC_PREFIX + "${routedByValue}")
    want("value.converter.schemas.enable", "false")
    if not c.get("database.password", "").startswith("${env:"):
        problems.append("database.password must be a ${env:…} reference, never a value")
    if int(c.get("heartbeat.interval.ms", "0")) <= 0:
        problems.append("heartbeat.interval.ms must be > 0 (lets the slot advance when idle)")
    # 5.2 proof: a heartbeat alone did NOT free WAL written by another database (40 MB stayed
    # pinned). A tiny transactional message in OUR database gives Debezium a position to
    # confirm; it is excluded, so it never becomes a Kafka message. No heartbeat table needed.
    if "pg_logical_emit_message(true, 'cashflow.heartbeat'" not in c.get(
        "heartbeat.action.query", ""
    ):
        problems.append("heartbeat.action.query must emit the cashflow.heartbeat message")
    if c.get("message.prefix.exclude.list") != r"cashflow\.heartbeat":
        problems.append("message.prefix.exclude.list must drop the heartbeat message")
    for key in ("id", "key", "payload"):
        column = c.get(f"{ROUTER}table.field.event.{key}")
        if column not in columns:
            problems.append(f"table.field.event.{key} = {column!r} is not an outbox column")
    if c.get(f"{ROUTER}table.field.event.key") != "partition_key":
        problems.append("the message key must be partition_key ({tenant}:{aggregate})")
    if c.get(f"{ROUTER}route.by.field") != "aggregate_type":
        problems.append("route.by.field must be aggregate_type (one topic per aggregate)")
    placed = _placements(c)
    for column, placement, _ in placed:
        if column not in columns:
            problems.append(f"additional field {column!r} is not an outbox column")
        if placement not in ("envelope", "header"):
            problems.append(f"additional field {column!r}: placement {placement!r}")
    envelope = {alias for _, p, alias in placed if p == "envelope"}
    headers = {alias for _, p, alias in placed if p == "header"} | {"id"}
    if missing := [f for f in ENVELOPE if f not in envelope]:
        problems.append(f"envelope fields missing: {missing}")
    if missing := [h for h in HEADERS if h not in headers]:
        problems.append(f"headers missing: {missing}")
    return problems


# ------------------------------------------------------------------ Kafka Connect's REST API
def _http(method: str, url: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(  # noqa: S310  (a URL from our settings, http only)
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode(errors="replace")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return 0, str(e)  # Connect is down or still starting


def status(settings: Settings, name: str) -> dict[str, Any] | None:
    code, body = _http("GET", f"{settings.kafka_connect_url}/connectors/{name}/status")
    return body if code == 200 else None


def register(settings: Settings, wait_s: float = 60.0) -> dict[str, Any]:
    """PUT the config (creates or updates: idempotent), then wait for RUNNING."""
    connector = load_connector()
    if problems := check_connector(connector):
        sys.exit("the connector JSON breaks our rules:\n  " + "\n  ".join(problems))
    name = connector["name"]
    url = f"{settings.kafka_connect_url}/connectors/{name}/config"
    code, body = _http("PUT", url, connector["config"])
    if code not in (200, 201):
        sys.exit(f"Kafka Connect refused the connector (HTTP {code}): {body}")
    print(f"connector {name}: {'created' if code == 201 else 'updated'}")
    deadline = time.monotonic() + wait_s
    while True:
        st = status(settings, name)
        tasks = (st or {}).get("tasks", [])
        states = [(st or {}).get("connector", {}).get("state")] + [t.get("state") for t in tasks]
        if tasks and all(s == "RUNNING" for s in states):
            print(f"connector {name}: RUNNING ({len(tasks)} task)")
            return st or {}
        if any(s == "FAILED" for s in states):
            trace = next((t.get("trace", "") for t in tasks if t.get("state") == "FAILED"), "")
            sys.exit(f"connector {name} FAILED:\n{trace[:2000]}")
        if time.monotonic() > deadline:
            sys.exit(f"connector {name} not RUNNING after {wait_s:.0f} s: {st}")
        time.sleep(1)


# ------------------------------------------------------------------ reading topics (tools)
@dataclass(frozen=True, slots=True)
class Message:
    partition: int
    offset: int
    headers: dict[str, str]
    key: str
    value: dict[str, Any]
    timestamp_ms: int | None = None  # when the producer (Debezium) wrote it to Kafka


def _tool(*args: str, timeout: float = 120.0) -> str:
    cmd = ["docker", "run", "--rm", "--network", NETWORK, "-e", "KAFKA_HEAP_OPTS=-Xmx128m"]
    cmd += ["--entrypoint", f"/opt/kafka/bin/{args[0]}", KAFKA_IMAGE, *args[1:]]
    done = subprocess.run(  # noqa: S603  (fixed program, our arguments)
        cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False
    )
    if done.returncode != 0 and not done.stdout:
        raise RuntimeError(f"{args[0]} failed: {done.stderr.strip()[-800:]}")
    return done.stdout


def list_topics() -> list[str]:
    out = _tool("kafka-topics.sh", "--bootstrap-server", BOOTSTRAP_INSIDE, "--list")
    return sorted(t for t in out.split() if t)


def describe_topics() -> str:
    return _tool("kafka-topics.sh", "--bootstrap-server", BOOTSTRAP_INSIDE, "--describe")


def parse_line(line: str) -> Message:
    """One kafka-console-consumer line, tab-separated: [CreateTime:ms,] Partition:p,
    Offset:o, headers, key, value."""
    stamp = None
    if line.startswith("CreateTime:"):
        first, line = line.split("\t", 1)
        stamp = int(first.removeprefix("CreateTime:"))
    partition, offset, headers, key, value = line.split("\t", 4)
    pairs = {}
    if headers != "NO_HEADERS":
        for item in headers.split(","):
            k, _, v = item.partition(":")
            pairs[k] = v
    return Message(
        int(partition.removeprefix("Partition:")),
        int(offset.removeprefix("Offset:")),
        pairs,
        key,
        json.loads(value),
        stamp,
    )


def read_topic(topic: str, idle_ms: int = 8000) -> list[Message]:
    """Every message of `topic` from the beginning (a fresh, uncommitted reader each time)."""
    out = _tool(
        "kafka-console-consumer.sh",
        "--bootstrap-server",
        BOOTSTRAP_INSIDE,
        "--topic",
        topic,
        "--from-beginning",
        "--timeout-ms",
        str(idle_ms),
        "--property",
        "print.timestamp=true",
        "--property",
        "print.partition=true",
        "--property",
        "print.offset=true",
        "--property",
        "print.headers=true",
        "--property",
        "print.key=true",
    )
    return [
        parse_line(line)
        for line in out.splitlines()
        if line.startswith(("CreateTime:", "Partition:"))
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("register", help="create or update the Debezium connector, wait for RUNNING")
    sub.add_parser("status", help="the connector's status")
    sub.add_parser("topics", help="list and describe the topics")
    tail = sub.add_parser("tail", help="print one topic's messages from the beginning")
    tail.add_argument("topic")
    args = parser.parse_args()

    settings = load_settings()
    if args.command == "register":
        if settings.events_backend is not EventsBackend.KAFKA:
            print(
                "note: EVENTS_BACKEND is 'postgres' in .env: Debezium publishes to Kafka, the"
                " poller keeps serving the Postgres consumers (5.2: no Kafka consumer yet)"
            )
        register(settings)
    elif args.command == "status":
        print(json.dumps(status(settings, load_connector()["name"]), indent=2))
    elif args.command == "topics":
        print(describe_topics())
    else:
        for m in read_topic(args.topic):
            headers = " ".join(f"{k}={v}" for k, v in m.headers.items())
            print(f"p{m.partition} @{m.offset}  key={m.key}  {headers}")
            print(f"   {json.dumps(m.value, ensure_ascii=False)}")


if __name__ == "__main__":
    main()
