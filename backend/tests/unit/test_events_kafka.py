"""Kafka mode's configuration (5.2, ADR-033): no Docker needed.

- the versioned Debezium connector maps onto OUR outbox columns and our rules (topic per
  aggregate, key = partition_key, envelope + headers incl. tenant_id and the event id,
  inserts-only publication, no snapshot, a heartbeat, the password only by reference);
- `check_connector` catches a broken mapping;
- the Compose file carries the logical-replication settings and pinned images;
- with `EVENTS_BACKEND=kafka` the Postgres relay refuses to start (no double delivery).
"""

from __future__ import annotations

import asyncio
import copy
import json
import re

import pytest

from cashflow.config import EventsBackend
from cashflow.db.models.ledger import Outbox
from cashflow.events import kafka
from cashflow.events.run import WrongBackend, require_postgres_backend, run
from tests.conftest import make_settings

COMPOSE = kafka.REPO_ROOT / "deploy" / "compose" / "docker-compose.yml"
MIGRATION = (
    kafka.REPO_ROOT
    / "backend"
    / "src"
    / "cashflow"
    / "db"
    / "migrations"
    / "versions"
    / "0026_outbox_publication.py"
)
ROLE_SCRIPT = kafka.REPO_ROOT / "deploy" / "compose" / "postgres" / "create-debezium-role.sh"


@pytest.fixture
def connector() -> dict[str, object]:
    return kafka.load_connector()


def test_the_versioned_connector_follows_every_rule(connector: dict[str, object]) -> None:
    assert kafka.check_connector(connector) == []


def test_the_router_reads_our_outbox_columns(connector: dict[str, dict[str, str]]) -> None:
    c = connector["config"]
    r = "transforms.outbox."
    columns = set(Outbox.__table__.columns.keys())
    assert c[f"{r}table.field.event.id"] == "id" in columns  # the event id
    assert c[f"{r}table.field.event.key"] == "partition_key" in columns  # {tenant}:{aggregate}
    assert c[f"{r}table.field.event.payload"] == "payload" in columns  # JSONB
    assert c[f"{r}route.by.field"] == "aggregate_type" in columns
    placed = {(col, place, alias) for col, place, alias in kafka._placements(c)}
    assert {
        ("id", "envelope", "event_id"),
        ("tenant_id", "envelope", "tenant_id"),
        ("tenant_id", "header", "tenant_id"),
        ("event_type", "envelope", "event_type"),
        ("event_type", "header", "event_type"),
        ("schema_version", "envelope", "schema_version"),
        ("schema_version", "header", "schema_version"),
        ("occurred_at", "envelope", "occurred_at"),
    } <= placed
    assert {col for col, _, _ in placed} <= columns


def test_one_topic_per_aggregate() -> None:
    assert kafka.topic_for("invoice") == "cashflow.invoice"
    assert kafka.topic_for("payment_proposal") == "cashflow.payment_proposal"


def test_the_router_runs_only_on_the_outbox_topic(connector: dict[str, dict[str, str]]) -> None:
    c = connector["config"]
    assert c["transforms.outbox.predicate"] == "isOutbox"
    assert re.fullmatch(c["predicates.isOutbox.pattern"], "cashflow.public.outbox")
    # Debezium's heartbeat records pass through untouched.
    assert not re.fullmatch(c["predicates.isOutbox.pattern"], "__debezium-heartbeat.cashflow")


def test_laptop_topics_have_3_partitions_and_one_copy(connector: dict[str, dict[str, str]]) -> None:
    c = connector["config"]
    assert c["topic.creation.default.partitions"] == "3"
    assert c["topic.creation.default.replication.factor"] == "1"


@pytest.mark.parametrize(
    ("key", "value", "problem"),
    [
        ("transforms.outbox.table.field.event.key", "aggregateid", "not an outbox column"),
        ("transforms.outbox.table.field.event.payload", "body", "not an outbox column"),
        ("database.password", "hunter2", "${env:"),
        ("snapshot.mode", "initial", "snapshot.mode"),
        ("transforms.outbox.table.json.payload.null.behavior", "ignore", "null.behavior"),
        ("publication.autocreate.mode", "all_tables", "publication.autocreate.mode"),
        ("heartbeat.interval.ms", "0", "heartbeat"),
        ("heartbeat.action.query", "", "heartbeat.action.query"),
        ("message.prefix.exclude.list", "", "message.prefix.exclude.list"),
        ("transforms.outbox.route.by.field", "event_type", "route.by.field"),
        (
            "transforms.outbox.table.fields.additional.placement",
            "id:envelope:event_id,tenant_id:envelope:tenant_id",
            "headers missing",
        ),
        (
            "transforms.outbox.table.fields.additional.placement",
            "tenant:header:tenant_id",
            "not an outbox column",
        ),
    ],
)
def test_a_broken_connector_is_caught(
    connector: dict[str, dict[str, str]], key: str, value: str, problem: str
) -> None:
    broken = copy.deepcopy(connector)
    broken["config"][key] = value
    assert any(problem in p for p in kafka.check_connector(broken)), kafka.check_connector(broken)


def test_the_connector_json_holds_no_secret() -> None:
    text = kafka.CONNECTOR_FILE.read_text(encoding="utf-8")
    config = json.loads(text)["config"]
    secretish = {k: v for k, v in config.items() if "password" in k or "secret" in k}
    assert secretish == {"database.password": "${env:CASHFLOW_DEBEZIUM_PASSWORD}"}


def test_a_console_consumer_line_is_parsed() -> None:
    value = {"event_id": "e1", "tenant_id": "t1", "payload": {"amount": "10.00"}}
    line = "\t".join(
        [
            "Partition:2",
            "Offset:7",
            "id:e1,tenant_id:t1,event_type:ar.payment.applied,schema_version:1",
            "t1:inv1",
            json.dumps(value),
        ]
    )
    m = kafka.parse_line(line)
    assert (m.partition, m.offset, m.key, m.value) == (2, 7, "t1:inv1", value)
    assert m.headers == {
        "id": "e1",
        "tenant_id": "t1",
        "event_type": "ar.payment.applied",
        "schema_version": "1",
    }


# ------------------------------------------------------------------ Postgres + Compose
def test_the_publication_carries_only_outbox_inserts() -> None:
    text = MIGRATION.read_text(encoding="utf-8")
    assert "CREATE PUBLICATION {PUBLICATION} FOR TABLE outbox WITH (publish = 'insert')" in text
    assert f'PUBLICATION = "{kafka.PUBLICATION}"' in text


def test_the_debezium_role_is_least_privilege() -> None:
    text = ROLE_SCRIPT.read_text(encoding="utf-8")
    assert "LOGIN REPLICATION" in text and "NOSUPERUSER" in text and "NOBYPASSRLS" in text
    grants = re.findall(r"^GRANT .*$", text, flags=re.MULTILINE)
    assert sorted(grants) == [
        "GRANT CONNECT ON DATABASE cashflow TO cashflow_debezium;",
        "GRANT SELECT ON public.outbox TO cashflow_debezium;",
        "GRANT USAGE ON SCHEMA public TO cashflow_debezium;",
    ]


def test_compose_postgres_has_logical_wal_and_a_wal_cap() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    assert "- wal_level=logical" in text
    assert "- max_slot_wal_keep_size=1GB" in text


def test_compose_events_images_are_pinned_and_capped() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    assert "image: apache/kafka:4.3.2" in text
    assert "image: quay.io/debezium/connect:3.7.1.Final" in text
    assert "KAFKA_HEAP_OPTS: -Xms256m -Xmx256m" in text
    assert "HEAP_OPTS: -Xms128m -Xmx320m" in text
    assert kafka.KAFKA_IMAGE == "apache/kafka:4.3.2"
    # Both run only on purpose (make events-up), never with `make up`.
    for service in ("kafka", "connect"):
        block = re.search(rf"^  {service}:\n((?:(?:    .*)?\n)+)", text, flags=re.MULTILINE)
        assert block is not None and "profiles: [events]" in block.group(1), service


# ------------------------------------------------------------------ no double delivery
def test_kafka_mode_stops_the_postgres_relay() -> None:
    require_postgres_backend(make_settings(events_backend=EventsBackend.POSTGRES))
    with pytest.raises(WrongBackend):
        require_postgres_backend(make_settings(events_backend=EventsBackend.KAFKA))


def test_the_relay_refuses_before_claiming_anything() -> None:
    """`run` raises before it even opens a database connection, so no delivery is claimed."""
    settings = make_settings(
        events_backend=EventsBackend.KAFKA,
        database_url="postgresql+asyncpg://nobody:x@127.0.0.1:1/none",
    )
    with pytest.raises(WrongBackend):
        asyncio.run(run(settings, poller=True, consumers=["signaller"], stop=asyncio.Event()))


def test_a_line_with_its_kafka_timestamp_is_parsed() -> None:
    line = "CreateTime:1764684000123	Partition:0	Offset:1	NO_HEADERS	k	{}"
    m = kafka.parse_line(line)
    assert (m.timestamp_ms, m.partition, m.offset, m.headers, m.key, m.value) == (
        1764684000123,
        0,
        1,
        {},
        "k",
        {},
    )
