"""The event catalog (5.3) stays true to the code: every event written has its aggregate (= its
Kafka topic) and its schema version listed, so a Kafka consumer finds it and never mistakes it
for a poison message.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from cashflow.events.bus import CONSUMERS
from cashflow.events.catalog import EVENT_AGGREGATES, SCHEMA_VERSIONS, SUBJECT_TYPES, topics_for
from tests.unit.test_outbox_review import _calls, _event_type

SRC = Path(__file__).resolve().parents[2] / "src" / "cashflow"


def _literal(call: ast.Call, name: str) -> str | None:
    [kw] = [k for k in call.keywords if k.arg == name]
    v = kw.value
    return v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else None


def _constant(name: str, where: str) -> str | None:
    """`SUBJECT = "collection_case"` in the module that calls add_event."""
    found = re.search(rf'^{name} = "([a-z_]+)"', (SRC / where).read_text(encoding="utf-8"), re.M)
    return found.group(1) if found else None


def test_every_event_written_is_in_the_catalog_with_its_aggregate() -> None:
    problems = []
    for where, call in _calls():
        event_type = _event_type(call)
        kw = next(k for k in call.keywords if k.arg == "aggregate_type")
        aggregate = _literal(call, "aggregate_type")
        if aggregate is None and isinstance(kw.value, ast.Name):
            aggregate = _constant(kw.value.id, where)
        if event_type.endswith("*"):  # f"collection.{event}", f"ar.outbound_message.{action}"
            types = [t for t in EVENT_AGGREGATES if t.startswith(event_type[:-1])]
            if not types:
                problems.append(f"{where}: nothing in the catalog for {event_type}")
        else:
            types = [event_type]
            if event_type not in EVENT_AGGREGATES:
                problems.append(f"{where}: {event_type} is not in the catalog")
                continue
        for t in types:
            # The approval events take the subject's type (an expression): any subject type.
            expected = {aggregate} if aggregate else SUBJECT_TYPES
            if not expected <= EVENT_AGGREGATES[t]:
                problems.append(f"{where}: {t} aggregate {expected} not in the catalog")
    assert problems == []


def test_the_collection_case_events_are_all_listed() -> None:
    case = (SRC / "collections" / "case.py").read_text(encoding="utf-8")
    written = {f"collection.{e}" for e in re.findall(r'event="([a-z_]+)"', case)}
    assert written and written <= EVENT_AGGREGATES.keys()


def test_every_type_has_a_schema_version_and_every_consumer_a_topic() -> None:
    assert SCHEMA_VERSIONS.keys() == EVENT_AGGREGATES.keys()
    assert all(v == frozenset({1}) for v in SCHEMA_VERSIONS.values())  # 5.4 adds versions
    for consumer, types in CONSUMERS.items():
        assert topics_for(types), consumer
