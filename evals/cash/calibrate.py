"""Cash matching, phase 2.4b: calibrate the AI matcher on synthetic hard lines, Haiku vs Sonnet.

    cd backend && uv run python ../evals/cash/calibrate.py                # replay (free, offline)
    cd backend && uv run python ../evals/cash/calibrate.py --mode record  # real calls, costs $
    cd backend && uv run python ../evals/cash/calibrate.py --write        # report + maps
    make eval                                                             # the gate (2.6)

**Data:** `synthetic_hard.json` (300 lines from `corpus/tools/generate_hard_lines.py`, labelled
synthetic). Each line stands alone against the corpus ERP as loaded; the rules must return no
proposal for every one (checked here and by a unit test), so each is a line the AI step sees.

**Per run** (`sonnet` = the `reason` class as configured; `haiku` = the same prompt with
`reason` moved to the small class, low effort; `sonnet_no_extractor` = Sonnet given only the
facts code can read itself, no quarantined extractor: the 2.4d check of whether the extractor
earns its call), through the real gateway (`llm.offline`):
1. The AI answers every line (`matching.ai.suggest`: quarantined extract, then match).
2. Split 60/40 by pattern with a fixed seed. On the 60%: fit the isotonic map
   (stated confidence → share of right answers) over the proposals.
3. On the 40%: ECE before and after, AUROC of the stated confidence, a reliability table,
   and for each threshold on the calibrated score: precision, its one-sided 95%
   Clopper-Pearson lower bound, recall. `auto_apply_from` = the lowest threshold whose lower
   bound is >= 0.99, else None (review-only). With 120 test lines no threshold can pass:
   299 right in a row are needed. The run says so instead of pretending.

Outputs (`--write`): `evals/reports/2.4b_calibration.md` and one map per model under
`backend/src/cashflow/matching/calibrations/` (evidence "synthetic": never unlocks auto-apply).
The gate (`make eval`) replays it and compares with `evals/baselines/cash_calibration.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import datetime as dt
import json
import random
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.config import load_settings
from cashflow.db.enums import LlmMode
from cashflow.llm.catalog import Catalog, ModelClass, TaskSpec, load_catalog
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.types import FixtureMissing, ProviderError, ProviderUnavailable, SchemaError
from cashflow.llm.usage import UsageRecord
from cashflow.matching import ai, calibration
from cashflow.matching.rules import NoMatch, Proposal, decide

sys.path.insert(0, str(Path(__file__).parent))
import run as rules_eval  # the corpus ERP in memory
import run_ai  # the AI context, built exactly as for the 2.4a eval

LINES = Path(__file__).with_name("synthetic_hard.json")
REPORT = rules_eval.ROOT / "evals" / "reports" / "2.4b_calibration.md"
# run key -> (the matcher's model class, whether the quarantined extractor runs first)
MODELS = {
    "sonnet": (ModelClass.MID, True),
    "haiku": (ModelClass.SMALL, True),
    "sonnet_no_extractor": (ModelClass.MID, False),
}
SPLIT_SEED = 2026
FIT_SHARE = 0.6
THRESHOLDS = (0.80, 0.85, 0.90, 0.95, 0.97, 0.98, 0.99)
BUDGET_USD = Decimal("5")  # per model; the user's cap is $10 for the whole 2.4b recording
CONCURRENCY = 6


def load_lines() -> list[dict[str, Any]]:
    data = json.loads(LINES.read_text(encoding="utf-8"))
    if not data.get("synthetic") or not all(ln["synthetic"] for ln in data["lines"]):
        raise ValueError("the calibration set must be labelled synthetic")
    return list(data["lines"])


def split(lines: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """60/40 within each pattern, so both halves have every kind of hard line."""
    rng = random.Random(SPLIT_SEED)  # noqa: S311 - a reproducible split, not security
    fit: set[str] = set()
    test: set[str] = set()
    for pattern in sorted({ln["pattern"] for ln in lines}):
        ids = sorted(ln["id"] for ln in lines if ln["pattern"] == pattern)
        rng.shuffle(ids)
        cut = round(len(ids) * FIT_SHARE)
        fit.update(ids[:cut])
        test.update(ids[cut:])
    return fit, test


def catalog_for(model: str) -> Catalog:
    catalog = load_catalog()
    tasks = dict(catalog.tasks)
    spec = tasks[ai.MATCH_TASK]
    tasks[ai.MATCH_TASK] = TaskSpec(MODELS[model][0], spec.max_output_tokens)
    return dataclasses.replace(catalog, tasks=tasks)


def kind(got: dict[str, str], expect: dict[str, str], error: bool) -> str:
    if error:
        return "error"  # the line would wait for a person, as in production
    if got:
        return "found" if got == expect else "wrong"
    return "missed" if expect else "honest_none"


async def answer_all(
    mode: LlmMode, model: str, usage_sink: list[UsageRecord] | None = None
) -> tuple[list[dict[str, Any]], Decimal]:
    # Replay needs no settings at all (CI has no .env); only a recording reads the API key.
    settings = load_settings() if mode is not LlmMode.REPLAY else None
    providers = providers_from_settings(settings) if settings is not None else {}
    gateway, usage = offline_gateway(
        mode,
        dict(providers),
        BUDGET_USD,
        catalog=catalog_for(model),
        keep_recorded=True,
        # ADR-031: LLM_GLOBAL_PRIMARY=openrouter records through OpenRouter; replay unaffected
        global_primary=settings.llm_global_primary.value if settings is not None else None,
    )
    book = rules_eval.Book.load()
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(ln: dict[str, Any]) -> dict[str, Any]:
        amount = Decimal(ln["amount"])
        facts = book.facts(amount, ln["currency"], ln["reference_text"], ln["payer_name"])
        if not isinstance(decide(facts), NoMatch):
            raise ValueError(f"{ln['id']}: the rules decide this line; it isn't a hard line")
        payment = ai.Payment(
            amount, ln["currency"], dt.date.fromisoformat(ln["value_date"]), ln["reference_text"]
        )
        ctx = run_ai._context(book, ln["reference_text"], ln["payer_name"], amount)
        seen = bool(ai.candidates(facts, ctx))
        error = False
        got: Proposal | NoMatch | None = None
        async with gate:
            try:
                got = await ai.suggest(
                    gateway,
                    run_ai.TENANT,
                    payment,
                    facts,
                    ctx,
                    "eval-calib",
                    use_extractor=MODELS[model][1],
                )
            except (SchemaError, ProviderError, ProviderUnavailable, FixtureMissing):
                error = True
        alloc = (
            {a.invoice.number: f"{a.amount:.2f}" for a in got.allocations}
            if isinstance(got, Proposal)
            else {}
        )
        return {
            "id": ln["id"],
            "pattern": ln["pattern"],
            "seen_by_ai": seen,
            "expect": ln["expect"],
            "got": alloc,
            "confidence": float(got.confidence) if isinstance(got, Proposal) else 0.0,
            "model": got.model if isinstance(got, Proposal) else None,
            "outcome": kind(alloc, ln["expect"], error),
        }

    try:
        results = await asyncio.gather(*(one(ln) for ln in load_lines()))
    finally:
        for p in providers.values():
            await p.aclose()
        if usage_sink is not None:
            usage_sink.extend(usage.rows)
    return list(results), usage.cost_usd


def measure(results: list[dict[str, Any]], fit: set[str], test: set[str]) -> dict[str, Any]:
    proposals = [r for r in results if r["got"]]
    fit_points = [
        (r["confidence"], int(r["outcome"] == "found")) for r in proposals if r["id"] in fit
    ]
    mapping = calibration.fit_isotonic(fit_points)
    held = [r for r in proposals if r["id"] in test]
    raw = [r["confidence"] for r in held]
    cal = [mapping(s) for s in raw]
    labels = [int(r["outcome"] == "found") for r in held]
    answerable = sum(1 for r in results if r["id"] in test and r["expect"])
    at: dict[str, Any] = {}
    auto_from = None
    for t in THRESHOLDS:
        auto = [y for c, y in zip(cal, labels, strict=True) if c >= t]
        lower = calibration.lower_bound_95(sum(auto), len(auto))
        at[f"{t:.2f}"] = {
            "auto_applied": len(auto),
            "correct": sum(auto),
            "precision": round(sum(auto) / len(auto), 4) if auto else None,
            "precision_lower_95": round(lower, 4),
            "recall": round(sum(auto) / answerable, 4) if answerable else None,
        }
        if auto_from is None and auto and lower >= calibration.TARGET_PRECISION:
            auto_from = t
    auc = calibration.auroc(raw, labels)

    def bins(probs: list[float]) -> list[dict[str, Any]]:
        return [
            {
                "bin": f"{b.low:.1f}-{b.high:.1f}",
                "n": b.count,
                "mean_confidence": round(b.mean_confidence, 3),
                "accuracy": round(b.accuracy, 3),
            }
            for b in calibration.reliability(probs, labels)
        ]

    def counts(rows: list[dict[str, Any]]) -> dict[str, int]:
        keys = ("found", "wrong", "honest_none", "missed", "error")
        return {k: sum(1 for r in rows if r["outcome"] == k) for k in keys}

    return {
        "lines": len(results),
        "seen_by_ai": sum(1 for r in results if r["seen_by_ai"]),
        "outcomes_all": counts(results),
        "outcomes_test": counts([r for r in results if r["id"] in test]),
        "by_pattern": {
            p: counts([r for r in results if r["pattern"] == p])
            for p in sorted({r["pattern"] for r in results})
        },
        "fit_proposals": len(fit_points),
        "test_proposals": len(held),
        "test_wrong_proposals": len(held) - sum(labels),
        "auroc_stated": round(auc, 4) if auc is not None else None,
        "ece_stated": round(calibration.ece(raw, labels), 4),
        "ece_calibrated": round(calibration.ece(cal, labels), 4),
        "reliability_stated": bins(raw),
        "reliability_calibrated": bins(cal),
        "isotonic": {
            "starts": list(mapping.starts),
            "values": [round(v, 4) for v in mapping.values],
        },
        "at_threshold": at,
        "auto_apply_from": auto_from,
        "right_in_a_row_needed": calibration.needed_for(),
        "models_answering": sorted({r["model"] for r in results if r["model"]}),
        "outcome_by_line": {r["id"]: r["outcome"] for r in results},
    }


def bar(share: float) -> str:
    return "█" * round(share * 20)


def report_md(
    runs: dict[str, dict[str, Any]], costs: dict[str, str], n_fit: int, n_test: int
) -> str:
    out = [
        f"# AI matcher calibration: {ai.EXTRACT_PROMPT} + {ai.MATCH_PROMPT} (synthetic hard lines)",
        "",
        "> Phase 2.4b built this eval; phase 2.4d (22 Nov 2026) re-recorded it with the v2 prompts"
        " (the extractor reports the kind of money; non-customer credits never reach the matcher)"
        " and added the `sonnet_no_extractor` run. The v1 results are in BUILD_LOG #029.",
        "",
        "> Generated by `evals/cash/calibrate.py --write`. **The lines are synthetic** "
        "(`corpus/tools/generate_hard_lines.py`, seed 2026), built from `master_data.json`; every "
        "one is a line the rules can't decide. Calibration is fitted on 60% "
        f"({n_fit} lines) and every number below the first table is measured on the other 40% "
        f"({n_test} lines), split by pattern with seed {SPLIT_SEED}.",
        "",
        "## Verdict",
        "",
    ]
    for m, r in runs.items():
        verdict = (
            f"auto-apply could start at calibrated {r['auto_apply_from']:.2f}"
            if r["auto_apply_from"] is not None
            else "**review-only** (no threshold proves precision >= 0.99)"
        )
        out.append(f"- **{m}** ({', '.join(r['models_answering'])}): {verdict}.")
    out += [
        f"- Proving 0.99 with the one-sided 95% Clopper-Pearson bound needs "
        f"{calibration.needed_for()} right answers in a row above the threshold; the test half "
        f"has {n_test} lines in all. And the evidence is synthetic, which the production gate "
        "(`calibration.auto_apply_allowed`) never accepts: the real threshold needs real "
        "labelled corrections (8.4).",
        "",
        "## Outcomes on all 300 lines",
        "",
        "| Model | Seen by AI | Found | Wrong | Honest none | Missed | Error | Recording cost |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for m, r in runs.items():
        o = r["outcomes_all"]
        out.append(
            f"| {m} | {r['seen_by_ai']} | {o['found']} | {o['wrong']} | {o['honest_none']} | "
            f"{o['missed']} | {o['error']} | {costs.get(m, 'replayed: $0')} |"
        )
    out += ["", "### By pattern (found / wrong / honest none / missed / error)", ""]
    patterns = sorted(next(iter(runs.values()))["by_pattern"])
    out.append("| Pattern | " + " | ".join(runs) + " |")
    out.append("|---|" + "---|" * len(runs))
    for p in patterns:
        cells = []
        for r in runs.values():
            c = r["by_pattern"][p]
            keys = ("found", "wrong", "honest_none", "missed", "error")
            cells.append(" / ".join(str(c[k]) for k in keys))
        out.append(f"| {p} | " + " | ".join(cells) + " |")
    out += [
        "",
        "## Held-out 40%: does the stated confidence mean anything?",
        "",
        "| Model | Proposals | Wrong | AUROC (stated) | ECE stated | ECE calibrated |",
        "|---|---|---|---|---|---|",
    ]
    for m, r in runs.items():
        auc = "n/a" if r["auroc_stated"] is None else f"{r['auroc_stated']:.3f}"
        out.append(
            f"| {m} | {r['test_proposals']} | {r['test_wrong_proposals']} | {auc} | "
            f"{r['ece_stated']:.3f} | {r['ece_calibrated']:.3f} |"
        )
    out += [
        "",
        "AUROC 0.5 = the confidence can't tell right from wrong; 1.0 = every right answer is "
        "more confident than every wrong one. ECE = how far stated (or calibrated) confidence is "
        "from the real share of right answers, weighted by bin size (0 = perfect).",
    ]
    for m, r in runs.items():
        for label in ("stated", "calibrated"):
            key = f"reliability_{label}"
            out += [
                "",
                f"### Reliability, {m}, {label} confidence (held-out)",
                "",
                "| Bin | n | Mean confidence | Share right | |",
                "|---|---|---|---|---|",
            ]
            out += [
                f"| {b['bin']} | {b['n']} | {b['mean_confidence']:.3f} | {b['accuracy']:.3f} | "
                f"`{bar(b['accuracy']):<20}` |"
                for b in r[key]
            ]
        out += [
            "",
            f"### Thresholds on the calibrated score, {m} (held-out)",
            "",
            "| Threshold | Auto-applied | Correct | Precision | Lower 95% bound | Recall |",
            "|---|---|---|---|---|---|",
        ]
        for t, a in r["at_threshold"].items():
            prec = "-" if a["precision"] is None else f"{a['precision']:.3f}"
            rec = "-" if a["recall"] is None else f"{a['recall']:.3f}"
            out.append(
                f"| {t} | {a['auto_applied']} | {a['correct']} | {prec} | "
                f"{a['precision_lower_95']:.3f} | {rec} |"
            )
    return "\n".join(out) + "\n"


async def evaluate(
    mode: LlmMode, models: list[str], usage_sink: list[UsageRecord] | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    lines = load_lines()
    fit, test = split(lines)
    runs: dict[str, Any] = {}
    costs: dict[str, str] = {}
    for m in models:
        results, cost = await answer_all(mode, m, usage_sink)
        runs[m] = measure(results, fit, test)
        if mode is LlmMode.RECORD:
            costs[m] = f"${cost}"
    return {"fit_lines": len(fit), "test_lines": len(test), "models": runs}, costs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument("--models", default=",".join(MODELS))
    parser.add_argument("--write", action="store_true", help="the report and the maps")
    args = parser.parse_args()
    models = [m for m in args.models.split(",") if m]
    report, costs = asyncio.run(evaluate(LlmMode(args.mode), models))
    for m, r in report["models"].items():
        skip = ("reliability", "outcome_by", "by_")
        brief = {k: v for k, v in r.items() if not k.startswith(skip)}
        print(m, json.dumps(brief, indent=1), costs.get(m, ""))
    if args.write:
        REPORT.parent.mkdir(exist_ok=True)
        REPORT.write_text(
            report_md(report["models"], costs, report["fit_lines"], report["test_lines"]),
            encoding="utf-8",
        )
        calibration.CALIBRATIONS.mkdir(exist_ok=True)
        for m, r in report["models"].items():
            if not MODELS[m][1]:
                continue  # the comparison run is not a production path: no map
            for model_id in r["models_answering"]:
                cal = calibration.Calibration(
                    method=ai.METHOD,
                    model=model_id,
                    evidence="synthetic",
                    mapping=calibration.IsotonicMap(
                        tuple(r["isotonic"]["starts"]), tuple(r["isotonic"]["values"])
                    ),
                    auto_apply_from=r["auto_apply_from"],
                )
                path = calibration.file_for(ai.METHOD, model_id)
                extra = {
                    "measured_on": "evals/cash/synthetic_hard.json (synthetic, 60% fit / 40% test)",
                    "report": "evals/reports/2.4b_calibration.md",
                    "eval_model_key": m,
                }
                path.write_text(json.dumps(cal.to_json(extra), indent=1) + "\n", encoding="utf-8")
        print(f"wrote {REPORT} and the maps in {calibration.CALIBRATIONS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
