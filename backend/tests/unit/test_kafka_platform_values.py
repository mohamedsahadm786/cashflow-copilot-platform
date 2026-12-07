"""6.2b (ADR-038): the Kafka platform chart's topics, consumers and connector are the code's.

`deploy/helm/kafka-platform/values.yaml` declares every topic (KafkaTopic) and every consumer's
topics (its KafkaUser ACLs). A new event type or consumer added to the code without its topic
or ACL would fail in the cluster (topics are code, the brokers never auto-create one); this
test fails first, here. The connector must keep every M5 setting of the Compose connector
(deploy/compose/debezium/cashflow-outbox.json): the Kubernetes differences are named below.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]  # PyYAML (dev env), no stubs installed

from cashflow.events.bus import CONSUMERS
from cashflow.events.catalog import EVENT_AGGREGATES, topic_for, topics_for
from cashflow.events.kafka_consumers import dlq_topic, group_id

ROOT = Path(__file__).resolve().parents[3]
CHART = ROOT / "deploy" / "helm" / "kafka-platform"
COMPOSE_CONNECTOR = ROOT / "deploy" / "compose" / "debezium" / "cashflow-outbox.json"
APP_VALUES = ROOT / "deploy" / "helm" / "cashflow" / "values.yaml"


def values(name: str = "values.yaml") -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((CHART / name).read_text(encoding="utf-8"))
    return data


def test_one_topic_per_aggregate_type_of_the_catalog() -> None:
    v = values()["topics"]
    aggregates = sorted({a for aggs in EVENT_AGGREGATES.values() for a in aggs})
    assert v["aggregates"] == aggregates
    assert v["prefix"] == "cashflow."
    assert [v["prefix"] + a for a in aggregates] == [topic_for(a) for a in aggregates]


def test_each_consumer_reads_exactly_the_topics_its_event_types_need() -> None:
    declared = values()["consumers"]
    assert set(declared) == set(CONSUMERS)
    for consumer, types in CONSUMERS.items():
        assert declared[consumer]["topics"] == topics_for(types), consumer


def test_names_match_the_consumers_code() -> None:
    """Group = cashflow.<consumer>, DLQ = cashflow.dlq.<consumer> (kafka_consumers.py): the
    chart builds both from topics.prefix, so the prefix must give the code's names."""
    prefix = values()["topics"]["prefix"]
    for consumer in CONSUMERS:
        assert group_id(consumer) == f"{prefix}{consumer}"
        assert dlq_topic(consumer) == f"{prefix}dlq.{consumer}"


def test_m5_partitions_and_retention_per_environment() -> None:
    prod, k3d = values()["topics"], values("values-k3d.yaml")["topics"]
    assert prod["retentionMs"] == 7 * 24 * 3600 * 1000  # BLUEPRINT 10.2
    assert prod["dlqPartitions"] == 1  # an offset names one message (ADR-034)
    assert (prod["partitions"], prod["replicas"], prod["minInsyncReplicas"]) == (6, 3, 2)
    assert (k3d["partitions"], k3d["replicas"], k3d["minInsyncReplicas"]) == (3, 1, 1)


def test_the_connector_keeps_every_compose_setting() -> None:
    compose = json.loads(COMPOSE_CONNECTOR.read_text(encoding="utf-8"))["config"]
    chart = values()["cdc"]["connector"]
    # Kubernetes differences, on purpose: the database is a value (+ TLS), the class and
    # tasks are KafkaConnector fields, and topics are code (no topic.creation.*).
    k8s_only = {
        "connector.class",
        "tasks.max",
        "database.hostname",
        "database.port",
        "database.dbname",
        "database.user",
        "database.password",
    }
    dropped = {k for k in compose if k.startswith("topic.creation.")}
    expected = {k: v for k, v in compose.items() if k not in k8s_only | dropped}
    assert {k: str(v) for k, v in chart["config"].items()} == expected
    assert chart["class"] == compose["connector.class"]
    assert str(chart["tasksMax"]) == compose["tasks.max"]
    assert values()["cdc"]["database"]["user"] == compose["database.user"]
    # The M5 lessons, named: nulls kept, heartbeat via a logical message in our database.
    assert chart["config"]["transforms.outbox.table.json.payload.null.behavior"] == "optional_bytes"
    assert "pg_logical_emit_message" in chart["config"]["heartbeat.action.query"]


def test_the_app_chart_knows_the_same_consumers() -> None:
    app = yaml.safe_load(APP_VALUES.read_text(encoding="utf-8"))
    assert sorted(app["kafka"]["consumers"]) == sorted(CONSUMERS)
    assert app["kafka"]["usernamePrefix"] == "cashflow-"  # KafkaUser cashflow-<consumer>
