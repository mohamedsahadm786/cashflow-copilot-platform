"""One suite's result, the same shape for every suite (phase 2.6, ADR-010).

    {"suite": "cash_ai", "format": 1,
     "cases": {"total": 10, "corpus": 10, "synthetic": 0, "production": 0},
     "llm": {"calls": 20, "cost_usd_live": "0.0290", "cost_per_case_usd": "0.002900",
             "tokens": {...}, "latency_ms": {"p50": 2310, "p95": 2456, "recorded": 20},
             "prompts": [...], "models": [...]},
     "details": {...the suite's own numbers, incl. "outcome_by_line"...}}

- **cases** keeps hand-labelled corpus, generated (synthetic) and labelled production cases
  apart: a number proven on synthetic cases is never presented as a production number.
- **cost_usd_live** is what the run would cost live, from the recorded tokens and today's
  price table (`llm/models.toml`); a replay itself costs $0.
- **latency** comes from the recordings (2.6 onwards); calls recorded earlier have none, and
  the report says how many calls it is based on instead of inventing a number.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from cashflow.db.enums import LlmTask
from cashflow.llm.catalog import Catalog
from cashflow.llm.types import Usage
from cashflow.llm.usage import UsageRecord

FORMAT = 1
SOURCES = ("corpus", "synthetic", "production")
MICRO = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class SuiteRun:
    """What a suite hands to the harness: its numbers, its cases, and the LLM calls made."""

    details: dict[str, Any]
    cases: Mapping[str, int]  # source → count; keys from SOURCES
    calls: list[UsageRecord]


def percentile(values: list[int], q: float) -> int | None:
    """Nearest-rank percentile (no interpolation: every reported value was really measured)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def live_cost(calls: Iterable[UsageRecord], catalog: Catalog) -> Decimal:
    prices = {spec.model: spec for spec in catalog.models.values()}
    total = Decimal(0)
    for call in calls:
        # A call refused before a model was chosen costs nothing; so does an embedding (3.4:
        # the local model, $0 per call, not in the price table).
        if call.model is None or call.task is LlmTask.EMBED:
            continue
        spec = prices.get(call.model)
        if spec is None:
            raise ValueError(f"{call.model} is not in the price table (llm/models.toml)")
        total += spec.cost(call.usage)
    return total


def llm_summary(calls: list[UsageRecord], cases: int, catalog: Catalog) -> dict[str, Any]:
    tokens = sum((c.usage for c in calls), Usage())
    cost = live_cost(calls, catalog)
    measured = [c.latency_ms for c in calls if c.latency_ms > 0]
    per_case = (cost / cases).quantize(MICRO, rounding=ROUND_HALF_UP) if cases else Decimal(0)
    return {
        "calls": len(calls),
        "cost_usd_live": str(cost),
        "cost_per_case_usd": str(per_case),
        "tokens": {
            "input": tokens.input_tokens,
            "output": tokens.output_tokens,
            "cache_read": tokens.cache_read_tokens,
            "cache_write": tokens.cache_write_tokens,
        },
        "latency_ms": {
            "p50": percentile(measured, 50),
            "p95": percentile(measured, 95),
            "recorded": len(measured),
        },
        "prompts": sorted({str(c.prompt) for c in calls}),
        "models": sorted({c.model for c in calls if c.model}),
    }


def result(suite: str, run: SuiteRun, catalog: Catalog) -> dict[str, Any]:
    unknown = set(run.cases) - set(SOURCES)
    if unknown:
        raise ValueError(f"{suite}: unknown case sources {sorted(unknown)}")
    cases = {"total": sum(run.cases.values())} | {s: run.cases.get(s, 0) for s in SOURCES}
    return {
        "suite": suite,
        "format": FORMAT,
        "cases": cases,
        "llm": llm_summary(run.calls, cases["total"], catalog),
        "details": run.details,
    }


def flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    """`{"a": {"b": [1, 2]}}` → `{"a.b": 2}`: every leaf by its dotted path; a list counts
    as its length (e.g. `wrong_proposals`: the number of wrong proposals)."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, inner in value.items():
            out.update(flatten(inner, f"{prefix}.{key}" if prefix else str(key)))
        return out
    if isinstance(value, list):
        return {prefix: len(value)}
    return {prefix: value}
