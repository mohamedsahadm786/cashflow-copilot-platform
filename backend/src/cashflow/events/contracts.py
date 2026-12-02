"""Event payload contracts (phase 5.4, ADR-035): one JSON Schema file per event type and version.

    events/schemas/<event_type>/v<N>.json      the payload's contract, version N (2020-12)
    events/schemas/_envelope/v1.json           the Kafka message value around it (BLUEPRINT 10.1)

**Two readings of one file:**
- **Producer (strict):** `add_event` validates every payload against its type's **current**
  version before it is written, with `additionalProperties: false` as written in the file. A
  field the code writes but the schema doesn't name fails the transaction (and the test that
  wrote it): the contract and the code can't drift apart.
- **Consumer (open):** a consumer validates the payload it reads with every `additionalProperties`
  removed (`_open`): an unknown field is ignored, never an error ("tolerant reader"), so a
  producer may add an optional field before every consumer knows it. The reserved `_trace` key
  (2.5) is one such field.

**Versions:** `read_payload(event_type, version, payload)` returns the payload at the current
version: an older one goes through the upcasters (`upcasters.py`); a version with no file (a
producer newer than this consumer) or no upcaster is `Unreadable` → the consumer's DLQ (Kafka)
or `dead` (Postgres). The compatibility rules between versions are `schema_check.py`'s.

The format names checked are ours (`uuid`, `date`, `date-time`), so a validation never
depends on which optional packages are installed (jsonschema skips formats it can't check).
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from cashflow.events import upcasters

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
ENVELOPE = "_envelope"
VERSION_FILE = re.compile(r"^v([1-9][0-9]*)\.json$")
UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

FORMATS = FormatChecker(formats=())


def _is_uuid(value: object) -> bool:
    return not isinstance(value, str) or bool(UUID.match(value))


def _is_date(value: object) -> bool:
    if isinstance(value, str):
        dt.date.fromisoformat(value)
    return True


def _is_date_time(value: object) -> bool:
    if isinstance(value, str):
        if "T" not in value and "t" not in value:
            raise ValueError("a date-time needs a T between the date and the time")
        dt.datetime.fromisoformat(value)
    return True


FORMATS.checks("uuid")(_is_uuid)
FORMATS.checks("date", raises=ValueError)(_is_date)
FORMATS.checks("date-time", raises=ValueError)(_is_date_time)


class InvalidEvent(ValueError):
    """A producer tried to write a payload its own contract doesn't allow (a bug: fix the
    code or the schema; never catch it)."""


class Unreadable(Exception):
    """A consumer can't read this payload as it is: retrying can't help (DLQ / dead)."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind, self.detail = kind, detail


# ------------------------------------------------------------------ the files
def load_dir(root: Path) -> dict[str, dict[int, dict[str, Any]]]:
    """`{event_type: {version: schema}}` for every `<type>/v<N>.json` under `root`."""
    out: dict[str, dict[int, dict[str, Any]]] = {}
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("__")):
        for file in sorted(folder.iterdir()):
            found = VERSION_FILE.match(file.name)
            if found is None:
                continue
            out.setdefault(folder.name, {})[int(found.group(1))] = json.loads(
                file.read_text(encoding="utf-8")
            )
    return out


@cache
def _all() -> dict[str, dict[int, dict[str, Any]]]:
    return load_dir(SCHEMA_DIR)


def event_types() -> frozenset[str]:
    """Every event type that has at least one schema file (the envelope excluded)."""
    return frozenset(t for t in _all() if t != ENVELOPE)


def versions(event_type: str) -> frozenset[int]:
    return frozenset(_all().get(event_type, {}))


def current_version(event_type: str) -> int:
    found = versions(event_type)
    if not found:
        raise KeyError(f"no schema file for event type {event_type!r} (events/schemas/)")
    return max(found)


def schema(event_type: str, version: int | None = None) -> dict[str, Any]:
    return _all()[event_type][current_version(event_type) if version is None else version]


# ------------------------------------------------------------------ validators
def _open(node: Any) -> Any:
    """The consumer's reading: the same schema with every `additionalProperties` removed."""
    if isinstance(node, dict):
        return {k: _open(v) for k, v in node.items() if k != "additionalProperties"}
    if isinstance(node, list):
        return [_open(v) for v in node]
    return node


def validator(schema_: Mapping[str, Any], *, strict: bool) -> Draft202012Validator:
    body = copy.deepcopy(dict(schema_)) if strict else _open(dict(schema_))
    body.pop("examples", None)
    Draft202012Validator.check_schema(body)
    return Draft202012Validator(body, format_checker=FORMATS)


@cache
def _validator(event_type: str, version: int, strict: bool) -> Draft202012Validator:
    return validator(schema(event_type, version), strict=strict)


def errors(schema_: Mapping[str, Any], payload: Any, *, strict: bool) -> list[str]:
    """Human-readable problems, the first few (empty = valid)."""
    return _messages(validator(schema_, strict=strict), payload)


def _messages(v: Draft202012Validator, payload: Any, limit: int = 3) -> list[str]:
    found = sorted(v.iter_errors(payload), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(map(str, e.absolute_path)) or '(payload)'}: {e.message}" for e in found][
        :limit
    ]


def validate_produced(event_type: str, payload: Mapping[str, Any]) -> int:
    """The producer's check (strict, the current version). Returns that version."""
    version = current_version(event_type)
    problems = _messages(_validator(event_type, version, True), dict(payload))
    if problems:
        raise InvalidEvent(f"{event_type} v{version} payload breaks its schema: {problems}")
    return version


def read_payload(event_type: str, version: object, payload: Any) -> dict[str, Any]:
    """The consumer's road: a payload of any known version → the current version's payload,
    checked (open). Raises `Unreadable` with a kind the DLQ headers carry."""
    if type(version) is not int or version not in versions(event_type):
        raise Unreadable("unknown_schema_version", f"{event_type} v{version!r}")
    if not isinstance(payload, dict):
        raise Unreadable("bad_envelope", "payload is not a JSON object")
    out: dict[str, Any] = payload
    current = current_version(event_type)
    if version < current:
        try:
            out = upcasters.upcast(event_type, version, current, out)
        except upcasters.NoUpcaster as exc:
            raise Unreadable("no_upcaster", str(exc)) from None
        except Exception as exc:  # an upcaster that can't handle this payload: poison
            raise Unreadable("upcast_failed", f"{type(exc).__name__}: {exc}"[:300]) from None
    problems = _messages(_validator(event_type, current, False), out)
    if problems:
        raise Unreadable("invalid_payload", f"{event_type} v{current}: {problems}"[:500])
    return out
