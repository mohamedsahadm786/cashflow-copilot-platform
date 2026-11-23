"""The regression gate (phase 2.6; rules agreed with the user 23 Nov 2026).

`evals/gates.toml` gives each suite's metrics a rule, by glob over the flattened result
(`details.at_threshold.*.recall`). Replays are deterministic (same recordings → same
answers), so a gated quality metric may not move the wrong way **at all**: there is no noise
for a tolerance to absorb, only regressions for it to hide.

| rule          | passes when                    | for                                            |
|---------------|--------------------------------|------------------------------------------------|
| zero          | now == 0 (a list: empty)       | wrong auto-applies, wrong AI answers: money     |
| no_drop       | now >= baseline                | precision, recall, found, the lower bound       |
| no_rise       | now <= baseline                | missed, ECE                                    |
| equal         | now == baseline                | set sizes, `auto_apply_from` (stays closed)    |
| max_rise_pct  | now <= baseline * (1 + pct/100) | cost per case (10 %)                          |

Every other leaf that changed is reported, not gated. A rule that matches nothing fails (a
typo must not switch a gate off silently), and so does a gated metric that disappeared. A
reviewed entry in `evals/waivers.toml` turns one failing check into a visible "waived".
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from cashflow.evals.report import flatten

CASE_KEY = ".outcome_by_line."


class Rule(StrEnum):
    ZERO = "zero"
    NO_DROP = "no_drop"
    NO_RISE = "no_rise"
    EQUAL = "equal"
    MAX_RISE_PCT = "max_rise_pct"


class Verdict(StrEnum):
    SAME = "same"
    IMPROVED = "improved"
    FAILED = "failed"
    WAIVED = "waived"


@dataclass(frozen=True, slots=True)
class Gate:
    pattern: str
    rule: Rule
    limit: Decimal | None = None  # max_rise_pct only


@dataclass(frozen=True, slots=True)
class Waiver:
    suite: str
    pattern: str
    reason: str


@dataclass(frozen=True, slots=True)
class Check:
    metric: str
    rule: Rule
    baseline: Any
    now: Any
    verdict: Verdict
    why: str = ""


@dataclass(frozen=True, slots=True)
class Change:
    """A leaf that changed: a case's outcome, or an ungated number (reported, never failed)."""

    path: str
    baseline: Any
    now: Any


@dataclass(frozen=True, slots=True)
class SuiteGate:
    suite: str
    checks: list[Check]
    cases_changed: list[Change]
    ungated_changed: list[Change]
    new_suite: bool = False

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.verdict is Verdict.FAILED]

    @property
    def passed(self) -> bool:
        return not self.failed


def crashed(suite: str, why: str) -> SuiteGate:
    """A suite that couldn't run fails the gate, with the reason in the report."""
    return SuiteGate(
        suite, [Check("suite", Rule.EQUAL, "runs", "crashed", Verdict.FAILED, why)], [], []
    )


def parse_gates(config: Mapping[str, Any], suite: str) -> list[Gate]:
    """`[cash.rules] "details.wrong_proposals" = "zero"`; `max_rise_pct` takes `[rule, pct]`."""
    rules = config.get(suite, {}).get("rules", {})
    if not rules:
        raise ValueError(f"evals/gates.toml has no [{suite}.rules]")
    gates = []
    for pattern, spec in rules.items():
        if isinstance(spec, list):
            name, limit = spec
            gates.append(Gate(pattern, Rule(name), Decimal(str(limit))))
        else:
            gates.append(Gate(pattern, Rule(spec)))
    for gate in gates:
        if (gate.rule is Rule.MAX_RISE_PCT) != (gate.limit is not None):
            raise ValueError(f"{suite}: {gate.pattern}: only max_rise_pct takes a limit")
    return gates


def parse_waivers(config: Mapping[str, Any]) -> list[Waiver]:
    waivers = []
    for entry in config.get("waiver", []):
        if not str(entry.get("reason", "")).strip():
            raise ValueError(f"a waiver needs a reason: {entry}")
        waivers.append(Waiver(entry["suite"], entry["metric"], entry["reason"]))
    return waivers


def _number(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def judge(rule: Rule, base: Any, now: Any, limit: Decimal | None = None) -> tuple[Verdict, str]:
    if rule is Rule.EQUAL:
        return (Verdict.SAME, "") if now == base else (Verdict.FAILED, "must not change")
    n, b = _number(now), _number(base)
    if rule is Rule.ZERO:
        if n == 0:
            return Verdict.SAME if base == now else Verdict.IMPROVED, ""
        return Verdict.FAILED, "must be 0"
    if now == base:
        return Verdict.SAME, ""
    if n is None:
        return Verdict.FAILED, "now undefined" if now is None else "now not a number"
    if b is None:  # e.g. AUROC undefined before (no wrong answer to rank), defined now
        return Verdict.IMPROVED, "newly measurable"
    if rule is Rule.NO_DROP:
        return (Verdict.IMPROVED, "") if n > b else (Verdict.FAILED, "dropped")
    if rule is Rule.NO_RISE:
        return (Verdict.IMPROVED, "") if n < b else (Verdict.FAILED, "rose")
    if limit is None:
        raise ValueError("max_rise_pct needs a limit")
    if n <= b:
        return Verdict.IMPROVED if n < b else Verdict.SAME, ""
    ceiling = b * (1 + limit / 100)
    if n <= ceiling:
        return Verdict.SAME, f"+{(n / b - 1) * 100:.1f}% (allowed {limit}%)" if b else ""
    if b == 0:
        return Verdict.FAILED, "new cost where there was none"
    return Verdict.FAILED, f"+{(n / b - 1) * 100:.1f}% > {limit}%"


def compare(
    suite: str,
    baseline: Mapping[str, Any] | None,
    now: Mapping[str, Any],
    gates: list[Gate],
    waivers: Sequence[Waiver] = (),
) -> SuiteGate:
    """Check `now` against `baseline` (None: a new suite, nothing to regress from)."""
    flat_now = flatten(now)
    if baseline is None:
        return SuiteGate(suite, [], [], [], new_suite=True)
    flat_base = flatten(baseline)
    checks: list[Check] = []
    gated: set[str] = set()
    for gate in gates:
        paths = sorted(
            p for p in flat_base.keys() | flat_now.keys() if fnmatch.fnmatchcase(p, gate.pattern)
        )
        if not paths:
            checks.append(
                Check(gate.pattern, gate.rule, None, None, Verdict.FAILED, "rule matches nothing")
            )
            continue
        for path in paths:
            if path in gated:
                continue  # the first rule that matches a path decides it
            gated.add(path)
            base, cur = flat_base.get(path), flat_now.get(path)
            if path not in flat_now:
                verdict, why = Verdict.FAILED, "gated metric disappeared"
            elif path not in flat_base:
                verdict, why = Verdict.IMPROVED, "new metric"
            else:
                verdict, why = judge(gate.rule, base, cur, gate.limit)
            waiver = next(
                (w for w in waivers if w.suite == suite and fnmatch.fnmatchcase(path, w.pattern)),
                None,
            )
            if verdict is Verdict.FAILED and waiver is not None:
                verdict, why = Verdict.WAIVED, f"{why}; waived: {waiver.reason}"
            checks.append(Check(path, gate.rule, base, cur, verdict, why))
    changed = [
        Change(p, flat_base.get(p), flat_now.get(p))
        for p in sorted(flat_base.keys() | flat_now.keys())
        if p not in gated and flat_base.get(p) != flat_now.get(p)
    ]
    return SuiteGate(
        suite,
        checks,
        cases_changed=[c for c in changed if CASE_KEY in c.path],
        ungated_changed=[c for c in changed if CASE_KEY not in c.path],
    )
