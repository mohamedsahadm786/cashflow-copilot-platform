"""`make schema-check` (5.4, ADR-035): what is a compatible change and what is breaking."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from cashflow.events import contracts, schema_check
from cashflow.events.catalog import EVENT_AGGREGATES

T = "ar.email.received"
U = {"type": "string", "format": "uuid"}


def v(
    n: int, props: dict[str, Any], required: list[str], example: dict[str, Any]
) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:cashflow:event:{T}:v{n}",
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
        "examples": [example],
    }


E1 = "01a23795-07bb-7f22-8a76-decda078491a"
E2 = "01a23795-04a7-7360-ad61-9f39566c8f9f"
BASE = v(
    1,
    {
        "email_id": U,
        "connection_id": U,
        "kind": {"type": "string", "enum": ["a", "b"]},
        "count": {"type": "integer", "minimum": 0},
        "amount": {"type": "string", "pattern": "^[0-9]+\\.[0-9]{2}$"},
        "note": {"type": ["string", "null"]},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    ["email_id", "connection_id", "kind"],
    {"email_id": E1, "connection_id": E2, "kind": "a"},
)


def edited(change: Any) -> dict[str, Any]:
    new = copy.deepcopy(BASE)
    change(new)
    return new


def problems(old: dict[str, Any], new: dict[str, Any]) -> schema_check.Report:
    report = schema_check.Report()
    schema_check.compare(old, new, f"{T} v1", report, 2)
    return report


COMPATIBLE = {
    "add an optional field": lambda s: s["properties"].update(channel={"type": "string"}),
    "required -> optional": lambda s: s["required"].remove("kind"),
    "widen a type (+null)": lambda s: s["properties"]["kind"].update(
        type=["string", "null"], enum=["a", "b", None]
    ),
    "integer -> number": lambda s: s["properties"]["count"].update(type="number"),
    "widen an enum": lambda s: s["properties"]["kind"]["enum"].append("c"),
    "drop a pattern": lambda s: s["properties"]["amount"].pop("pattern"),
    "drop a format": lambda s: s["properties"]["connection_id"].pop("format"),
    "lower a minimum": lambda s: s["properties"]["count"].update(minimum=-5),
    "open the object": lambda s: s.update(additionalProperties=True),
    "a description changes": lambda s: s.update(description="clearer words"),
}

BREAKING = {
    "remove a field": (lambda s: s["properties"].pop("note"), "field removed or renamed"),
    "rename a field": (
        lambda s: (
            s["properties"].update(mailbox_id=s["properties"].pop("connection_id")),
            s["required"].remove("connection_id"),
        ),
        "field removed or renamed",
    ),
    "add a required field": (
        lambda s: (
            s["properties"].update(channel={"type": "string"}),
            s["required"].append("channel"),
        ),
        "new required field",
    ),
    "optional -> required": (lambda s: s["required"].append("note"), "optional → required"),
    "change a type": (lambda s: s["properties"]["count"].update(type="string"), "is breaking"),
    "narrow a type (-null)": (
        lambda s: s["properties"]["note"].update(type="string"),
        "is breaking",
    ),
    "narrow an enum": (lambda s: s["properties"]["kind"]["enum"].remove("b"), "removed"),
    "add an enum": (lambda s: s["properties"]["note"].update(enum=["x", None]), "enum was added"),
    "add a format": (lambda s: s["properties"]["note"].update(format="uuid"), "format"),
    "change a pattern": (lambda s: s["properties"]["amount"].update(pattern="^[0-9]+$"), "pattern"),
    "raise a minimum": (lambda s: s["properties"]["count"].update(minimum=1), "minimum"),
    "nested: narrow array items": (
        lambda s: s["properties"]["tags"]["items"].update(type="integer"),
        "tags[]",
    ),
}


@pytest.mark.parametrize("name", sorted(COMPATIBLE))
def test_compatible_changes_pass(name: str) -> None:
    report = problems(BASE, edited(COMPATIBLE[name]))
    assert report.errors == []


@pytest.mark.parametrize("name", sorted(BREAKING))
def test_breaking_changes_fail_and_say_what_to_do(name: str) -> None:
    change, words = BREAKING[name]
    report = problems(BASE, edited(change))
    assert report.errors, name
    assert any(words in e for e in report.errors), report.errors
    assert all("v2.json" in e and "upcaster" in e for e in report.errors)


def test_number_back_to_integer_is_breaking() -> None:
    wider = edited(COMPATIBLE["integer -> number"])
    assert problems(wider, BASE).errors


def test_closing_an_open_object_is_breaking() -> None:
    assert problems(edited(COMPATIBLE["open the object"]), BASE).errors


def test_unknown_keywords_are_refused_not_ignored() -> None:
    report = schema_check.Report()
    schema_check.keywords(edited(lambda s: s["properties"]["note"].update(maxLength=3)), T, report)
    assert report.errors and "maxLength" in report.errors[0]


def _schemas(*versions: dict[str, Any]) -> dict[str, dict[int, dict[str, Any]]]:
    return {T: {i + 1: s for i, s in enumerate(versions)}}


def test_against_base_versions_are_kept_frozen_and_only_grow() -> None:
    renamed = v(
        2,
        {"email_id": U, "mailbox_id": U},
        ["email_id", "mailbox_id"],
        {"email_id": E1, "mailbox_id": E2},
    )
    base = _schemas(BASE)
    cases: list[tuple[schema_check.Schemas, str]] = [
        ({T: {}}, "deleted"),
        (_schemas(edited(COMPATIBLE["add an optional field"]), renamed), "frozen"),
        (_schemas(edited(BREAKING["rename a field"][0])), "field removed or renamed"),
    ]
    for head, words in cases:
        report = schema_check.Report()
        schema_check.check_against_base(base, head, report)
        assert any(words in e for e in report.errors), (words, report.errors)
    ok = schema_check.Report()
    schema_check.check_against_base(base, _schemas(BASE, renamed), ok)
    assert ok.errors == []


def test_every_older_version_must_upcast_into_the_newest() -> None:
    renamed = v(
        2,
        {"email_id": U, "mailbox_id": U},
        ["email_id", "mailbox_id"],
        {"email_id": E1, "mailbox_id": E2},
    )
    head = _schemas(BASE, renamed)
    missing = schema_check.Report()
    schema_check.check_upcasters(head, missing, registry={})
    assert missing.errors == [f"{T} v1: no upcaster v1 → v2 (events/upcasters.py)"]

    wrong = schema_check.Report()  # keeps connection_id: the strict v2 refuses it
    schema_check.check_upcasters(head, wrong, registry={(T, 1): lambda p: p})
    assert wrong.errors and all("connection_id" in e or "mailbox_id" in e for e in wrong.errors)

    def rename(p: dict[str, Any]) -> dict[str, Any]:
        keep = {k: x for k, x in p.items() if k in ("email_id",)}
        return keep | {"mailbox_id": p["connection_id"]}

    right = schema_check.Report()
    schema_check.check_upcasters(head, right, registry={(T, 1): rename})
    assert right.errors == []


def test_file_rules_gaps_ids_examples_and_the_catalog() -> None:
    report = schema_check.Report()
    no_example = edited(lambda s: s.pop("examples"))
    bad_id = edited(lambda s: s.update({"$id": "x"}))
    schema_check.check_files({T: {1: no_example, 3: bad_id}}, [T, "ar.other"], report)
    text = "\n".join(report.errors)
    assert "ar.other: in the catalog but has no schema" in text
    assert "must be v1..vN with no gap" in text
    assert "needs at least one realistic example" in text
    assert "$id must be" in text


def test_the_repository_schemas_pass_against_themselves() -> None:
    head = contracts.load_dir(contracts.SCHEMA_DIR)
    report = schema_check.run(head, head, EVENT_AGGREGATES)
    assert report.errors == []
    assert len(head) == len(EVENT_AGGREGATES) + 1  # + the envelope


@pytest.mark.parametrize("full", [True, False])
def test_synthesised_payloads_pass_their_own_schema(full: bool) -> None:
    for event_type in EVENT_AGGREGATES:
        body = contracts.schema(event_type)
        sample = schema_check.synthesise(body, full=full)
        assert contracts.errors(body, sample, strict=True) == [], event_type
