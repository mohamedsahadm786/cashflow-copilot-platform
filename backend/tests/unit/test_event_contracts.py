"""Event contracts (5.4, ADR-035): every event type has a schema, the producer is strict, the
consumer is tolerant, older versions are upcast, and what can't be read is refused."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from enum import StrEnum
from typing import Any

import pytest

from cashflow.auth.approvals import Outcome
from cashflow.db import enums as E
from cashflow.events import contracts, upcasters
from cashflow.events.catalog import CURRENT_VERSION, EVENT_AGGREGATES, SCHEMA_VERSIONS
from cashflow.events.outbox import TRACE_KEY

TYPES = sorted(EVENT_AGGREGATES)


def example(event_type: str) -> dict[str, Any]:
    return dict(contracts.schema(event_type)["examples"][0])


def test_every_catalog_type_has_a_schema_and_no_schema_is_orphaned() -> None:
    assert contracts.event_types() == set(EVENT_AGGREGATES)
    assert SCHEMA_VERSIONS.keys() == EVENT_AGGREGATES.keys()
    assert all(CURRENT_VERSION[t] == max(SCHEMA_VERSIONS[t]) for t in TYPES)
    assert contracts.versions(contracts.ENVELOPE) == {1}


@pytest.mark.parametrize("event_type", TYPES)
def test_each_schema_is_closed_and_its_realistic_example_passes_the_producer(
    event_type: str,
) -> None:
    body = contracts.schema(event_type)
    assert body["type"] == "object" and body["additionalProperties"] is False
    assert body["$id"] == f"urn:cashflow:event:{event_type}:v{CURRENT_VERSION[event_type]}"
    assert set(body["required"]) <= set(body["properties"])
    version = contracts.validate_produced(event_type, example(event_type))
    assert version == CURRENT_VERSION[event_type]


@pytest.mark.parametrize("event_type", TYPES)
def test_the_producer_refuses_an_unnamed_field_and_a_missing_required_one(event_type: str) -> None:
    with pytest.raises(contracts.InvalidEvent, match="Additional properties"):
        contracts.validate_produced(event_type, example(event_type) | {"surprise": 1})
    required = contracts.schema(event_type)["required"]
    payload = example(event_type)
    del payload[required[0]]
    with pytest.raises(contracts.InvalidEvent, match="required property"):
        contracts.validate_produced(event_type, payload)


@pytest.mark.parametrize("event_type", TYPES)
def test_a_consumer_reads_unknown_fields_and_the_trace_key(event_type: str) -> None:
    payload = example(event_type) | {"added_later": "x", TRACE_KEY: {"traceparent": "00-ab-cd-01"}}
    assert contracts.read_payload(event_type, 1, payload) == payload


def test_money_ids_and_dates_are_checked_as_strings() -> None:
    p = example("ar.payment.applied")
    for field, bad in (
        ("amount", 25000.0),  # a float: money is a decimal string
        ("amount", "25000"),  # :.2f always has two decimals
        ("amount", "25,000.00"),
        ("invoice_id", "INV-1"),  # not a uuid
        ("value_date", "10/11/2026"),
        ("approved_by", 7),
    ):
        with pytest.raises(contracts.InvalidEvent):
            contracts.validate_produced("ar.payment.applied", p | {field: bad})
    assert contracts.validate_produced("ar.payment.applied", p | {"approved_by": None}) == 1


def test_the_envelope_schema_matches_a_5_2_message_value() -> None:
    env = dict(contracts.schema(contracts.ENVELOPE)["examples"][0])
    assert contracts.errors(contracts.schema(contracts.ENVELOPE), env, strict=True) == []
    env["schema_version"] = 0
    assert contracts.errors(contracts.schema(contracts.ENVELOPE), env, strict=True)


# Fields whose values come from a Python enum: the schema must list exactly those values, so a
# new member can't be written before the schema allows it (adding it there is compatible).
ENUM_FIELDS: list[tuple[str, str, type[StrEnum]]] = [
    ("ar.approval.recorded", "subject_type", E.ApprovalSubject),
    ("ar.approval.recorded", "decision", E.Decision),
    ("ar.approval.recorded", "role", E.Role),
    ("ar.approval.recorded", "needs_role", E.Role),
    ("ar.approval.needs_manual_action", "subject_type", E.ApprovalSubject),
    ("ar.approval.needs_manual_action", "role", E.Role),
    ("ar.invoice.synced", "status", E.InvoiceStatus),
    ("ar.email.classified", "classification", E.EmailClassification),
    ("ar.email.classified", "language", E.EmailLanguage),
    ("ar.dispute.opened", "claim_type", E.DisputeClaimType),
    ("ar.dispute.recommended", "needs_role", E.Role),
    ("ar.dispute.decided", "outcome", Outcome),
    ("ar.dispute.decided", "status", E.DisputeStatus),
    ("ar.dispute.decided", "action", E.DecidedAction),
    ("ar.dispute.decided", "needs_role", E.Role),
    ("ar.dispute.resolved", "outcome", E.DisputeOutcome),
    ("ar.dispute.saga_failed", "status", E.DisputeStatus),
    ("ar.outbound_message.drafted", "language", E.ReplyLanguage),
    ("ar.outbound_message.decided", "status", E.OutboundStatus),
    ("ar.outbound_message.decided", "outcome", Outcome),
    ("sales_hold.released", "reason", E.SalesHoldRelease),
    ("collection.case_paused", "reason", E.CollectionPause),
    ("collection.case_resumed", "was", E.CollectionPause),
    ("collection.case_closed", "outcome", E.CollectionOutcome),
    ("collection.case_closed", "status", E.CollectionStatus),
    # P2-11: contracts and policies uploaded from the web app.
    *(
        (f"document.{t}", "kind", E.DocumentKind)
        for t in ("uploaded", "indexed", "index_failed", "replaced", "deleted")
    ),
]


@pytest.mark.parametrize(("event_type", "field", "enum"), ENUM_FIELDS)
def test_schema_enums_equal_the_code_enums(
    event_type: str, field: str, enum: type[StrEnum]
) -> None:
    listed = [v for v in contracts.schema(event_type)["properties"][field]["enum"] if v is not None]
    assert sorted(listed) == sorted(m.value for m in enum)


# ------------------------------------------------------------------ versions and upcasters
@pytest.fixture
def v2(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """ar.email.received at v2: `connection_id` renamed `mailbox_id` (breaking) + its upcaster."""
    event_type = "ar.email.received"
    v1 = contracts.schema(event_type, 1)
    body = {
        **v1,
        "$id": f"urn:cashflow:event:{event_type}:v2",
        "properties": {
            "email_id": v1["properties"]["email_id"],
            "mailbox_id": {"type": "string", "format": "uuid"},
        },
        "required": ["email_id", "mailbox_id"],
    }
    schemas = {t: dict(vs) for t, vs in contracts._all().items()}
    schemas[event_type] = {1: v1, 2: body}
    monkeypatch.setattr(contracts, "_all", lambda: schemas)
    contracts._validator.cache_clear()

    def rename(p: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in p.items() if k != "connection_id"}
        return out | {"mailbox_id": p["connection_id"]}

    monkeypatch.setitem(upcasters.UPCASTERS, (event_type, 1), rename)
    yield event_type
    contracts._validator.cache_clear()


def test_an_old_payload_is_upcast_to_the_current_version_keeping_unknown_keys(v2: str) -> None:
    email, conn = str(uuid.uuid4()), str(uuid.uuid4())
    old = {"email_id": email, "connection_id": conn, TRACE_KEY: {"traceparent": "x"}}
    got = contracts.read_payload(v2, 1, old)
    assert got == {"email_id": email, "mailbox_id": conn, TRACE_KEY: {"traceparent": "x"}}
    assert old["connection_id"] == conn  # the input is never changed in place
    assert contracts.read_payload(v2, 2, got) == got
    assert contracts.validate_produced(v2, {"email_id": email, "mailbox_id": conn}) == 2


def test_no_upcaster_unknown_versions_and_bad_payloads_are_unreadable(
    v2: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = {"email_id": str(uuid.uuid4()), "connection_id": str(uuid.uuid4())}
    for version in (3, 0, "1"):
        with pytest.raises(contracts.Unreadable) as caught:
            contracts.read_payload(v2, version, good)
        assert caught.value.kind == "unknown_schema_version"
    with pytest.raises(contracts.Unreadable) as caught:
        contracts.read_payload(v2, 1, {"email_id": "e"})  # the upcaster's KeyError
    assert caught.value.kind == "upcast_failed"
    with pytest.raises(contracts.Unreadable) as caught:
        contracts.read_payload(v2, 2, {"email_id": "not-a-uuid", "mailbox_id": str(uuid.uuid4())})
    assert caught.value.kind == "invalid_payload"
    monkeypatch.delitem(upcasters.UPCASTERS, (v2, 1))
    with pytest.raises(contracts.Unreadable) as caught:
        contracts.read_payload(v2, 1, good)
    assert caught.value.kind == "no_upcaster"


def test_upcasters_chain_one_step_at_a_time_and_report_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry: dict[tuple[str, int], upcasters.Upcaster] = {
        ("t", 1): lambda p: p | {"a": 1},
        ("t", 2): lambda p: p | {"b": p["a"] + 1},
    }
    assert upcasters.upcast("t", 1, 3, {}, registry) == {"a": 1, "b": 2}
    assert upcasters.upcast("t", 3, 3, {"x": 0}, registry) == {"x": 0}
    assert upcasters.missing("t", 4, registry) == [3]
    with pytest.raises(upcasters.NoUpcaster, match="v3 to v4"):
        upcasters.upcast("t", 1, 4, {}, registry)
    monkeypatch.setattr(upcasters, "UPCASTERS", {})
    upcasters.upcaster("t", 1)(lambda p: p)
    with pytest.raises(ValueError, match="two upcasters"):
        upcasters.upcaster("t", 1)(lambda p: p)


def test_no_upcaster_is_registered_while_every_type_is_at_v1() -> None:
    assert upcasters.UPCASTERS == {}
    assert set(CURRENT_VERSION.values()) == {1}
