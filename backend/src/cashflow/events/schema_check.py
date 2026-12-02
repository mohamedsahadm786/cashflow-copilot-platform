"""`make schema-check` (phase 5.4, ADR-035): event schemas may only change in ways every
consumer can still read: Confluent's **BACKWARD_TRANSITIVE** rule, made precise for our JSON
Schemas.

    make schema-check                    # compare with origin/main
    make schema-check BASE=<git ref>     # compare with another ref

**The rule.** A consumer always reads with the **current** version (older payloads are upcast
first). BACKWARD = the new schema can read data written with the previous one; TRANSITIVE = with
**every** previous one (Confluent, "Schema Evolution and Compatibility": BACKWARD_TRANSITIVE).
Our files are closed (`additionalProperties: false`: a producer writes exactly what its schema
names), so "can read" is set inclusion: every payload the old schema accepts, the new one
accepts. Inclusion is transitive, so checking each change against the previous file (main's
copy) covers the whole history of a version; across versions, the upcasters carry old payloads
over and are checked here too.

Inside one version (an edit of `v<N>.json`), compatible = **new ⊇ old**:

    allowed (compatible)                     breaking (→ make it v<N+1> + an upcaster)
    add an optional field                    remove a field, or rename it (= remove + add)
    make a required field optional           add a required field; make an optional one required
    widen a type (integer→number, +null)     change or narrow a type
    widen an enum (add a value)              narrow an enum (remove a value); add an enum
    drop a format / pattern / minimum        add or change a format / pattern; raise a minimum
    open the object (additionalProperties)   close an open object

Across versions:
- version files are `v1.json … vN.json`, no gaps; a version that exists on BASE never
  disappears (its messages may still be in a topic, the outbox or a DLQ);
- only the newest version may change; older ones are **frozen**, byte for byte;
- every version below the newest has an upcaster chain to it, and the chain's output for the old
  version's `examples` and for a payload synthesised from the old schema validates (strict)
  against the newest.

Also: every event type in the catalog has a schema and every schema has a catalog row; each
`examples` entry validates against its own file (strict); the checker knows the keywords it
compares and refuses any other one (extend this file first, so nothing is compared by luck).

**Enum widening is allowed** because consumers deploy with (or before) producers here and must
treat a value they don't know as "not mine" (tolerant reader); a consumer that can't must be
changed in the same PR. Removing a value is breaking: old messages carry it.

Exit 0 = OK; 1 = a breaking change or a broken file, each named with what to do.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cashflow.events import contracts, upcasters

REPO = Path(__file__).resolve().parents[4]
SCHEMAS_IN_REPO = "backend/src/cashflow/events/schemas"

ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description", "examples"}
COMPARED = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "format",
    "pattern",
    "minimum",
}
FIX = "make it a new version (v{n}.json) + an upcaster in events/upcasters.py"


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def bad(self, where: str, what: str) -> None:
        self.errors.append(f"{where}: {what}")

    def note(self, where: str, what: str) -> None:
        self.notes.append(f"{where}: {what}")


Schemas = dict[str, dict[int, dict[str, Any]]]


# ------------------------------------------------------------------ one schema vs another
def _types(node: dict[str, Any]) -> set[str]:
    t = node.get("type")
    if t is None:
        return {"any"}
    return {t} if isinstance(t, str) else set(t)


def _covers(new: set[str], old: set[str]) -> bool:
    if "any" in new:
        return True
    if "any" in old:
        return False
    widened = new | ({"integer"} if "number" in new else set())
    return old <= widened


def keywords(node: dict[str, Any], where: str, report: Report) -> None:
    """Refuse keywords the comparison doesn't understand (anywhere in the tree)."""
    unknown = set(node) - ANNOTATIONS - COMPARED
    if unknown:
        report.bad(
            where,
            f"keyword(s) {sorted(unknown)} not understood by schema_check.py: extend it first",
        )
    for name, sub in (node.get("properties") or {}).items():
        keywords(sub, f"{where}.{name}", report)
    if isinstance(node.get("items"), dict):
        keywords(node["items"], f"{where}[]", report)


def compare(old: dict[str, Any], new: dict[str, Any], where: str, report: Report, n: int) -> None:
    """Report every way `new` rejects something `old` accepts (both closed schemas)."""
    fix = FIX.format(n=n)
    ot, nt = _types(old), _types(new)
    if not _covers(nt, ot):
        report.bad(where, f"type {sorted(ot)} → {sorted(nt)} is breaking; {fix}")
    elif nt != ot:
        report.note(where, f"type widened {sorted(ot)} → {sorted(nt)}")
    if "enum" in new:
        if "enum" not in old:
            report.bad(where, f"an enum was added (narrows the values); {fix}")
        else:
            gone = [v for v in old["enum"] if v not in new["enum"]]
            if gone:
                report.bad(where, f"enum value(s) {gone} removed (old messages carry them); {fix}")
            added = [v for v in new["enum"] if v not in old["enum"]]
            if added:
                report.note(
                    where,
                    f"enum widened by {added} (consumers must treat unknown values as not theirs)",
                )
    for kw in ("format", "pattern"):
        if kw in new and new.get(kw) != old.get(kw):
            report.bad(where, f"{kw} {old.get(kw)!r} → {new[kw]!r} narrows the values; {fix}")
    if "minimum" in new and ("minimum" not in old or new["minimum"] > old["minimum"]):
        report.bad(
            where, f"minimum {old.get('minimum')!r} → {new['minimum']!r} narrows the values; {fix}"
        )
    if "object" in ot & nt or "properties" in old or "properties" in new:
        _compare_object(old, new, where, report, n)
    if isinstance(old.get("items"), dict) or isinstance(new.get("items"), dict):
        compare(old.get("items") or {}, new.get("items") or {}, f"{where}[]", report, n)


def _compare_object(
    old: dict[str, Any], new: dict[str, Any], where: str, report: Report, n: int
) -> None:
    fix = FIX.format(n=n)
    old_props, new_props = old.get("properties") or {}, new.get("properties") or {}
    old_req, new_req = set(old.get("required") or []), set(new.get("required") or [])
    old_open = old.get("additionalProperties", True) is not False
    new_open = new.get("additionalProperties", True) is not False
    if old_open and not new_open:
        report.bad(where, f"the object was closed (additionalProperties: false); {fix}")
    for name, sub in old_props.items():
        here = f"{where}.{name}"
        if name not in new_props:
            if new_open:
                report.note(
                    here, "removed from an open object (still accepted as an unknown field)"
                )
            else:
                report.bad(here, f"field removed or renamed (old messages carry it); {fix}")
            continue
        compare(sub, new_props[name], here, report, n)
    for name in sorted(new_req - old_req):
        if name in old_props:
            report.bad(f"{where}.{name}", f"optional → required (old messages may lack it); {fix}")
        else:
            report.bad(f"{where}.{name}", f"new required field (old messages lack it); {fix}")
    for name in sorted(set(new_props) - set(old_props)):
        if name not in new_req:
            report.note(f"{where}.{name}", "optional field added")
    for name in sorted(old_req - new_req):
        if name in new_props:
            report.note(f"{where}.{name}", "required → optional")


# ------------------------------------------------------------------ synthetic payloads
SAMPLE_UUID = str(uuid.UUID(int=1))


def synthesise(node: dict[str, Any], *, full: bool) -> Any:
    """A value the schema accepts: every property (`full`) or the required ones only."""
    if "enum" in node:
        return node["enum"][0]
    types = [t for t in _types(node) if t != "null"] or ["null"]
    t = types[0]
    if t == "object" or "properties" in node:
        props = node.get("properties") or {}
        wanted = props if full else {k: props[k] for k in node.get("required") or [] if k in props}
        return {k: synthesise(v, full=full) for k, v in wanted.items()}
    if t == "array":
        items = node.get("items")
        return [synthesise(items, full=full)] if full and isinstance(items, dict) else []
    if t == "string":
        fmt, pattern = node.get("format"), node.get("pattern")
        if fmt == "uuid":
            return SAMPLE_UUID
        if fmt == "date":
            return "2026-11-10"
        if fmt == "date-time":
            return "2026-11-10T10:00:00+00:00"
        if pattern is not None:
            return "1.00"  # the decimal patterns; a sample that doesn't match fails loudly below
        return "x"
    if t in ("integer", "number"):
        return max(1, node.get("minimum", 1))
    if t == "boolean":
        return True
    return None


# ------------------------------------------------------------------ the checks
def check_files(schemas: Schemas, catalog: Iterable[str], report: Report) -> None:
    known = set(catalog)
    for t in sorted(known - set(schemas)):
        report.bad(t, "in the catalog but has no schema (events/schemas/<type>/v1.json)")
    for t in sorted(set(schemas) - known - {contracts.ENVELOPE}):
        report.bad(t, "a schema folder for an event type the catalog doesn't know")
    for t, by_version in sorted(schemas.items()):
        expected = list(range(1, len(by_version) + 1))
        if sorted(by_version) != expected:
            report.bad(t, f"versions {sorted(by_version)}: must be v1..vN with no gap")
        for v, body in sorted(by_version.items()):
            where = f"{t} v{v}"
            if body.get("$id") != f"urn:cashflow:event:{t}:v{v}":
                report.bad(where, f"$id must be urn:cashflow:event:{t}:v{v}")
            if body.get("type") != "object" or body.get("additionalProperties") is not False:
                report.bad(
                    where, "the top level must be a closed object (additionalProperties: false)"
                )
            keywords(body, where, report)
            try:
                examples = body.get("examples") or []
                if not examples:
                    report.bad(where, "needs at least one realistic example (`examples`)")
                for i, ex in enumerate(examples):
                    for problem in contracts.errors(body, ex, strict=True):
                        report.bad(f"{where} examples[{i}]", problem)
            except Exception as exc:  # an invalid JSON Schema
                report.bad(where, f"not a valid JSON Schema 2020-12: {exc}"[:300])


def check_upcasters(schemas: Schemas, report: Report, registry: Any = None) -> None:
    """Every older version reaches the newest through upcasters, and what comes out is valid."""
    for t, by_version in sorted(schemas.items()):
        if t == contracts.ENVELOPE or not by_version:
            continue
        newest = max(by_version)
        gaps = upcasters.missing(t, newest, registry)
        for v in gaps:
            report.bad(f"{t} v{v}", f"no upcaster v{v} → v{v + 1} (events/upcasters.py)")
        if gaps:
            continue
        for v in range(1, newest):
            old = by_version[v]
            samples = [
                *(old.get("examples") or []),
                synthesise(old, full=True),
                synthesise(old, full=False),
            ]
            for i, sample in enumerate(samples):
                try:
                    out = upcasters.upcast(t, v, newest, sample, registry)
                except Exception as exc:
                    report.bad(
                        f"{t} v{v}",
                        f"the upcasters failed on sample {i}: {type(exc).__name__}: {exc}",
                    )
                    continue
                for problem in contracts.errors(by_version[newest], out, strict=True):
                    report.bad(f"{t} v{v}→v{newest} sample {i}", problem)


def check_against_base(base: Schemas, head: Schemas, report: Report) -> None:
    """Nothing on BASE disappears; old versions are frozen; the newest only grows."""
    for t, base_versions in sorted(base.items()):
        head_versions = head.get(t, {})
        base_newest = max(base_versions)
        for v, old in sorted(base_versions.items()):
            where = f"{t} v{v}"
            if v not in head_versions:
                report.bad(
                    where,
                    "deleted, but messages of this version may still be in Kafka, the outbox or a DLQ: keep it",
                )
                continue
            new = head_versions[v]
            if v < base_newest or v < max(head_versions):
                if _canonical(old) != _canonical(new):
                    report.bad(
                        where, "an older version changed: versions below the newest are frozen"
                    )
                continue
            compare(old, new, where, report, v + 1)


def _canonical(body: dict[str, Any]) -> str:
    return json.dumps(body, sort_keys=True)


# ------------------------------------------------------------------ git
def base_schemas(ref: str) -> Schemas:
    """The schema files as they are on `ref` (git), parsed. An unknown ref fails loudly."""
    ok = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    if ok.returncode != 0:
        sys.exit(f"schema-check: git ref {ref!r} not found (fetch it first: git fetch origin main)")
    listed = subprocess.run(  # noqa: S603
        ["git", "ls-tree", "-r", "--name-only", ref, "--", SCHEMAS_IN_REPO],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    out: Schemas = {}
    for path in listed:
        parts = path[len(SCHEMAS_IN_REPO) + 1 :].split("/")
        if len(parts) != 2 or contracts.VERSION_FILE.match(parts[1]) is None:
            continue
        text = subprocess.run(  # noqa: S603
            ["git", "show", f"{ref}:{path}"],  # noqa: S607
            cwd=REPO,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
        version = int(contracts.VERSION_FILE.match(parts[1]).group(1))  # type: ignore[union-attr]
        out.setdefault(parts[0], {})[version] = json.loads(text)
    return out


def run(base: Schemas, head: Schemas, catalog: Iterable[str], registry: Any = None) -> Report:
    report = Report()
    check_files(head, catalog, report)
    check_upcasters(head, report, registry)
    check_against_base(base, head, report)
    return report


def main() -> None:
    from cashflow.events.catalog import EVENT_AGGREGATES

    parser = argparse.ArgumentParser(description="Event schema compatibility (BACKWARD_TRANSITIVE)")
    parser.add_argument("--base", default="origin/main", help="the git ref to compare with")
    args = parser.parse_args()
    # The messages hold arrows; Windows writes a redirected stdout in its ANSI code page,
    # which has none (found by the 5.4 proof: the check crashed instead of reporting).
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    head = contracts.load_dir(contracts.SCHEMA_DIR)
    base = base_schemas(args.base)
    report = run(base, head, EVENT_AGGREGATES)
    files = sum(len(v) for v in head.values())
    print(
        f"schema-check: {len(head)} schema folders, {files} files; base {args.base}:"
        f" {sum(len(v) for v in base.values())} files"
    )
    for note in report.notes:
        print(f"  note  {note}")
    for error in report.errors:
        print(f"  FAIL  {error}")
    if report.errors:
        print(f"schema-check: {len(report.errors)} problem(s): BREAKING")
        sys.exit(1)
    print("schema-check: OK (BACKWARD_TRANSITIVE)")


if __name__ == "__main__":
    main()
