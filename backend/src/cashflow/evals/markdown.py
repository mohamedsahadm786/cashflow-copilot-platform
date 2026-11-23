"""The gate's report as Markdown: the PR's job summary and `evals/reports/latest.md`.

Quality, cost and latency side by side (ADR-010), then why each failing check failed, then
which cases changed: the starting point for error analysis.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cashflow.evals.gate import Change, SuiteGate, Verdict

ICON = {Verdict.SAME: "✅", Verdict.IMPROVED: "⬆️", Verdict.FAILED: "❌", Verdict.WAIVED: "⚠️"}
MAX_ROWS = 25


def _cases(cases: Mapping[str, int]) -> str:
    parts = [f"{cases[s]} {s}" for s in ("corpus", "synthetic", "production") if cases.get(s)]
    return f"{cases['total']} ({', '.join(parts)})" if parts else str(cases["total"])


def _latency(llm: Mapping[str, Any]) -> str:
    lat = llm["latency_ms"]
    if not lat["recorded"]:
        return "not recorded"
    return f"{lat['p50']} / {lat['p95']} ms ({lat['recorded']}/{llm['calls']} calls)"


def _changes(title: str, changes: list[Change]) -> list[str]:
    if not changes:
        return []
    lines = [f"<details><summary>{title}: {len(changes)}</summary>", "", "| | baseline | now |"]
    lines.append("|---|---|---|")
    lines += [f"| `{c.path}` | {c.baseline} | {c.now} |" for c in changes[:MAX_ROWS]]
    if len(changes) > MAX_ROWS:
        lines.append(f"| … {len(changes) - MAX_ROWS} more | | |")
    return [*lines, "", "</details>", ""]


def render(
    results: Mapping[str, Mapping[str, Any]],
    gates: Mapping[str, SuiteGate],
    base_label: str,
    stale: list[str],
) -> str:
    ok = all(g.passed for g in gates.values()) and not stale
    out = [
        f"# Eval gate: {'✅ pass' if ok else '❌ FAIL'}",
        "",
        f"Replay of the committed recordings ($0, no network), compared with the baselines "
        f"on **{base_label}**. Rules: `evals/gates.toml`.",
        "",
        "| Suite | Cases | Checks | Live-equivalent cost | Cost / case | LLM calls "
        "| Latency p50 / p95 |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, g in gates.items():
        res = results.get(name)
        if res is None:
            out.append(f"| `{name}` | — | ❌ crashed | — | — | — | — |")
            continue
        llm = res["llm"]
        if g.new_suite:
            verdict = "🆕 new (no baseline)"
        else:
            counts = {v: sum(c.verdict is v for c in g.checks) for v in Verdict}
            verdict = " ".join(f"{ICON[v]} {n}" for v, n in counts.items() if n)
        out.append(
            f"| `{name}` | {_cases(res['cases'])} | {verdict} | ${llm['cost_usd_live']} "
            f"| ${llm['cost_per_case_usd']} | {llm['calls']} | {_latency(llm)} |"
        )
    out.append("")
    if stale:
        out += [
            "## ❌ Baseline files not updated",
            "",
            "These results differ from the committed baseline although every gate passed "
            "(an improvement, or an ungated change). Run `make eval w=1` and commit the "
            "baseline, so the reviewer sees the new numbers in the diff:",
            "",
            *[f"- `evals/baselines/{s}.json`" for s in stale],
            "",
        ]
    for name, g in gates.items():
        bad = [c for c in g.checks if c.verdict in (Verdict.FAILED, Verdict.WAIVED)]
        better = [c for c in g.checks if c.verdict is Verdict.IMPROVED]
        if not (bad or better or g.cases_changed or g.ungated_changed):
            continue
        out += [f"## `{name}`", ""]
        if bad:
            out += ["| | metric | rule | baseline | now | why |", "|---|---|---|---|---|---|"]
            out += [
                f"| {ICON[c.verdict]} | `{c.metric}` | {c.rule} | {c.baseline} | {c.now} "
                f"| {c.why} |"
                for c in bad
            ]
            out.append("")
        if better:
            out += _changes(
                "Improved (ratchet the baseline)",
                [Change(c.metric, c.baseline, c.now) for c in better],
            )
        out += _changes("Cases whose outcome changed", g.cases_changed)
        out += _changes("Other numbers that changed (not gated)", g.ungated_changed)
    return "\n".join(out).rstrip() + "\n"
