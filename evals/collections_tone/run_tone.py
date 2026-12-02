"""The tone judge vs the DESIGNED labels (phase 4.2, part 2).

    make eval-tone                     # replay ($0, offline): the numbers + the report
    make eval-tone-record              # live via the gateway (AI credit, hard cap $0.60)
    run_tone.py --mode record --only t01,t02,t03          # a 3-item smoke first (from backend/)

**Ground truth here = the designed labels** (`designed_labels`): an item the flaw generator
rewrote with one injected tone flaw is `bad`; a production draft with no injected flaw is
`good`, **by construction**. They are not human labels: the
human calibration is the 20-item spot check (`SPOTCHECK_20.csv`, `spotcheck.py`), still
open. A production draft the judge calls `bad` is therefore reported as a possible real
finding about the reminder prompt, not automatically as a judge error.

**The judge** is `tone_judge@vN` through the gateway (CLAUDE.md), task `classify`, on two
model classes (`JUDGES`: Haiku = `small`, Sonnet = `mid`; the class is part of the
recording key, so the runs never mix). Its `label` is recomputed in code from the four
criteria (all pass → good), never taken from the model (`code_label`).

**Metrics** (`tone_metrics`): Cohen's kappa with two 95% intervals (percentile bootstrap,
seeded: the primary; the large-sample SE formula: a cross-check), raw agreement, the
confusion matrix, precision / recall for `bad`; per language, per step, per flaw kind
(detection rate) and per severity; how often each criterion failed; every disagreement.

**Two item sets** (`ITEM_SETS`), the same 50 cases and ids: `reminder_v2` (the current
set: the 25 production items drafted by `collection_reminder@v2`, whose final notice names
the next step) and `reminder_v1` (frozen: the set the v1 numbers were first measured on).
The 25 flawed items are identical in both. The gate runs the current set and keeps the
frozen set's numbers under `previous_sets` (replayed, never re-recorded).

Recorded 2 Dec 2026 via OpenRouter → Anthropic (ADR-031: `LLM_GLOBAL_PRIMARY=openrouter`).
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import io
import json
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT, load_settings
from cashflow.db.enums import LlmMode, LlmTask
from cashflow.evals.report import llm_summary
from cashflow.llm.catalog import Catalog, ModelClass, TaskSpec, load_catalog
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.schemas import TONE_CRITERIA, ToneJudgement
from cashflow.llm.types import CallContext, PromptRef
from cashflow.llm.usage import UsageRecord
from tone_items import ITEMS, ITEMS_V1, KEYS, KEYS_V1, read_items, read_keys
from tone_metrics import agreement_block, full_block

TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000c0421")  # fixed: part of nothing secret
BUDGET_USD = Decimal("0.60")  # the agreed hard cap for part 2 (2 Dec 2026), all runs together
CONCURRENCY = 2
TASK = LlmTask.CLASSIFY
# Above the catalog's 1,024 for `classify`: the cap includes Sonnet's reasoning tokens, and
# an answer cut at the cap fails instead of being repaired. Each call reserves its worst
# case against the budget (Sonnet: ~$0.04), so it also bounds a runaway answer.
MAX_OUTPUT_TOKENS = 4096
WORKFLOW = "eval-collections-tone-judge"
TARGET_KAPPA = 0.70  # BUILD_PLAN 4.2 (against human labels); the bar for choosing a judge here
JUDGES: dict[str, ModelClass] = {"haiku": ModelClass.SMALL, "sonnet": ModelClass.MID}
# (prompt version, judge): every combination that has recordings. v1 stays even when a v2
# exists: both are reported (README, "never delete v1 results").
RUNS: tuple[tuple[int, str], ...] = ((1, "haiku"), (1, "sonnet"))
LABEL_SOURCE = "designed (synthetic, by construction); human calibration pending: SPOTCHECK_20"
REPORT = REPO_ROOT / "evals" / "reports" / "4.2_tone_judge.md"
STEP_ORDER = ("friendly", "firm", "final_notice")
CURRENT_SET = "reminder_v2"  # production items from collection_reminder@v2 (2 Dec 2026)
ITEM_SETS: dict[str, tuple[Path, Path]] = {
    "reminder_v2": (ITEMS, KEYS),
    "reminder_v1": (ITEMS_V1, KEYS_V1),  # frozen: the first measurement (v1 reminder)
}
PREVIOUS_SETS: tuple[str, ...] = ("reminder_v1",)


def run_name(version: int, judge: str) -> str:
    return f"v{version}_{judge}"


# ------------------------------------------------------------------ the designed labels


def designed_labels(keys: Sequence[dict[str, Any]]) -> dict[str, str]:
    """id → `bad` for an item with an injected flaw, `good` for an unmodified production
    draft. Refuses keys that contradict themselves (origin vs flaw vs intended)."""
    out: dict[str, str] = {}
    for k in keys:
        flawed = k["origin"] == "flawed"
        if flawed == (k["flaw"] == "none") or k["origin"] not in ("flawed", "production"):
            raise ValueError(f"{k['id']}: origin {k['origin']!r} and flaw {k['flaw']!r} disagree")
        label = "bad" if flawed else "good"
        if k["intended"] != label:
            raise ValueError(f"{k['id']}: intended {k['intended']!r}, designed {label!r}")
        out[k["id"]] = label
    return out


# ------------------------------------------------------------------ the judge


def judge_input(item: dict[str, Any]) -> dict[str, Any]:
    """What the judge sees: the context a reviewer has, never the facts block or the key."""
    return {
        "step": item["step"],
        "step_name": item["step_name"],
        "customer_tier": item["customer_tier"],
        "language": item["language"],
        "subject": item["subject"],
        "body": item["body"],
    }


def code_label(j: ToneJudgement) -> str:
    """The rubric's rule in code: `good` only when all four criteria pass."""
    return "good" if all(getattr(j, c).passed for c in TONE_CRITERIA) else "bad"


def catalog_for(judge: str) -> Catalog:
    catalog = load_catalog()
    tasks = dict(catalog.tasks)
    tasks[TASK] = TaskSpec(JUDGES[judge], MAX_OUTPUT_TOKENS)
    return dataclasses.replace(catalog, tasks=tasks)


async def judge_all(
    mode: LlmMode,
    version: int,
    judge: str,
    items: list[dict[str, Any]],
    budget: Decimal,
    usage_sink: list[UsageRecord],
) -> list[dict[str, Any]]:
    """One row per item: the code label, the model's own label, each criterion's verdict."""
    settings = load_settings() if mode is not LlmMode.REPLAY else None
    providers = providers_from_settings(settings) if settings is not None else {}
    gateway, usage = offline_gateway(
        mode,
        dict(providers),
        budget,
        catalog=catalog_for(judge),
        keep_recorded=True,
        global_primary=settings.llm_global_primary.value if settings is not None else None,
    )
    prompt = PromptRef("tone_judge", version)
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(item: dict[str, Any]) -> dict[str, Any]:
        async with limit:
            answer = await gateway.complete(
                task=TASK,
                tenant_id=TENANT,
                prompt=prompt,
                variables={"item": judge_input(item)},
                schema=ToneJudgement,
                ctx=CallContext(workflow_id=WORKFLOW),
            )
        j = answer.value
        return {
            "id": item["id"],
            "label": code_label(j),
            "model_label": j.label,
            "criteria": {
                c: {"passed": getattr(j, c).passed, "reason": getattr(j, c).reason}
                for c in TONE_CRITERIA
            },
        }

    try:
        return list(await asyncio.gather(*(one(it) for it in items)))
    finally:
        for p in providers.values():
            await p.aclose()
        usage_sink.extend(usage.rows)


# ------------------------------------------------------------------ the numbers


def _subset(
    ids: list[str], designed: dict[str, str], judged: dict[str, str]
) -> tuple[list[str], list[str]]:
    return [designed[i] for i in ids], [judged[i] for i in ids]


def score(
    items: list[dict[str, Any]],
    keys: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    version: int,
    judge: str,
) -> dict[str, Any]:
    """One run's details (the gate's numbers). Items not judged (a trial `--only`) are left
    out of every count."""
    designed = designed_labels(keys)
    key_of = {k["id"]: k for k in keys}
    item_of = {it["id"]: it for it in items}
    judged = {r["id"]: r["label"] for r in rows}
    ids = [it["id"] for it in items if it["id"] in judged]
    ref, got = _subset(ids, designed, judged)
    out: dict[str, Any] = {
        "prompt": str(PromptRef("tone_judge", version)),
        "model_class": JUDGES[judge].value,
    } | full_block(ref, got)

    def block(selected: list[str]) -> dict[str, Any]:
        r, g = _subset(selected, designed, judged)
        b = agreement_block(r, g)
        del b["confusion"]
        return b

    out["by_language"] = {
        lang: block([i for i in ids if item_of[i]["language"] == lang]) for lang in ("en", "ar")
    }
    out["by_step"] = {
        s: block([i for i in ids if item_of[i]["step_name"] == s]) for s in STEP_ORDER
    }
    by_flaw: dict[str, dict[str, Any]] = {}
    for kind in sorted({key_of[i]["flaw"] for i in ids} - {"none"}):
        of_kind = [i for i in ids if key_of[i]["flaw"] == kind]
        detected = sum(judged[i] == "bad" for i in of_kind)
        by_flaw[kind] = {
            "severity": key_of[of_kind[0]]["severity"],
            "items": len(of_kind),
            "detected": detected,
            "rate": round(detected / len(of_kind), 4),
        }
    # Sensitivity, not a new truth: the designed labels unchanged, the slice where the v1
    # production prompt and the rubric disagreed (a final notice must name the next step in
    # the rubric; `collection_reminder@v1` rule 4 never asked for it; v2 does) left out.
    out["without_production_final_notice"] = block(
        [
            i
            for i in ids
            if not (
                key_of[i]["origin"] == "production" and item_of[i]["step_name"] == "final_notice"
            )
        ]
    )
    out["by_flaw"] = by_flaw
    sev: dict[str, dict[str, Any]] = {}
    for name in ("clear", "subtle"):
        of = [i for i in ids if key_of[i]["severity"] == name]
        hit = sum(judged[i] == "bad" for i in of)
        sev[name] = {
            "items": len(of),
            "detected": hit,
            "rate": round(hit / len(of), 4) if of else None,
        }
    prod = [i for i in ids if key_of[i]["origin"] == "production"]
    prod_bad = sorted(i for i in prod if judged[i] == "bad")
    out["by_severity"] = sev
    out["production"] = {
        "items": len(prod),
        "called_bad": len(prod_bad),
        "called_bad_ids": prod_bad,
    }
    out["criteria_failed"] = {
        c: sum(not r["criteria"][c]["passed"] for r in rows if r["id"] in judged)
        for c in TONE_CRITERIA
    }
    out["criteria_failed_on_production"] = {
        c: sum(not r["criteria"][c]["passed"] for r in rows if r["id"] in prod)
        for c in TONE_CRITERIA
    }
    out["model_label_differs_from_rule"] = sorted(
        r["id"] for r in rows if r["model_label"] != r["label"]
    )
    out["disagreements"] = sorted(i for i in ids if designed[i] != judged[i])
    out["missed_flaw_ids"] = sorted(i for i in ids if designed[i] == "bad" and judged[i] == "good")
    out["outcome_by_line"] = {i: judged[i] for i in ids}
    out["targets"] = {
        "kappa_0_70": out["kappa"] is not None and out["kappa"] >= TARGET_KAPPA,
    }
    return out


def disagreement_rows(
    items: list[dict[str, Any]], keys: list[dict[str, Any]], rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every item where the judge and the designed label differ, with the judge's reasons."""
    designed = designed_labels(keys)
    key_of = {k["id"]: k for k in keys}
    item_of = {it["id"]: it for it in items}
    out = []
    for r in sorted(rows, key=lambda r: r["id"]):
        i = r["id"]
        if designed[i] == r["label"]:
            continue
        it, k = item_of[i], key_of[i]
        out.append(
            {
                "id": i,
                "language": it["language"],
                "step": it["step_name"],
                "tier": it["customer_tier"],
                "designed": designed[i],
                "judge": r["label"],
                "flaw": k["flaw"],
                "severity": k["severity"],
                "failed": {c: v["reason"] for c, v in r["criteria"].items() if not v["passed"]},
                "passed": {c: v["reason"] for c, v in r["criteria"].items() if v["passed"]},
            }
        )
    return out


def run_llm(calls: list[UsageRecord], cases: int, catalog: Catalog) -> dict[str, Any]:
    """Per-run cost (at today's price table) and latency, from the recordings."""
    s = llm_summary(calls, cases, catalog)
    return {
        k: s[k] for k in ("calls", "cost_usd_live", "cost_per_case_usd", "latency_ms", "models")
    }


async def evaluate(
    mode: LlmMode,
    usage_sink: list[UsageRecord] | None = None,
    runs: Sequence[tuple[int, str]] = RUNS,
    only: set[str] | None = None,
    budget: Decimal = BUDGET_USD,
    item_set: str = CURRENT_SET,
    previous: Sequence[str] = PREVIOUS_SETS,
) -> dict[str, Any]:
    """`item_set` (the gate's numbers), then each `previous` set under `previous_sets`
    (skipped for a trial `--only`; their calls are not added to `usage_sink`, so the
    cost per case stays the current set's)."""
    r = await _evaluate_set(mode, usage_sink, runs, only, budget, item_set)
    if only is None and previous:
        left = budget - sum((Decimal(v) for v in r["cost_usd_this_run"].values()), Decimal(0))
        r["previous_sets"] = {}
        for name in previous:
            p = await _evaluate_set(mode, None, runs, None, left, name)
            r["previous_sets"][name] = {k: v for k, v in p.items() if k != "rows"}
            r["previous_rows"] = r.get("previous_rows", {}) | {name: p["rows"]}
    return r


async def _evaluate_set(
    mode: LlmMode,
    usage_sink: list[UsageRecord] | None,
    runs: Sequence[tuple[int, str]],
    only: set[str] | None,
    budget: Decimal,
    item_set: str,
) -> dict[str, Any]:
    """Every run in `runs` on one item set, one after another (the budget is shared: each
    run gets what the runs before it left)."""
    items_path, keys_path = ITEM_SETS[item_set]
    items = [it for it in read_items(items_path) if only is None or it["id"] in only]
    keys = [k for k in read_keys(keys_path) if only is None or k["id"] in only]
    designed = designed_labels(keys)
    catalog = load_catalog()
    judges: dict[str, Any] = {}
    rows: dict[str, list[dict[str, Any]]] = {}
    spent: dict[str, str] = {}
    left = budget
    for version, judge in runs:
        calls: list[UsageRecord] = []
        got = await judge_all(mode, version, judge, items, left, calls)
        name = run_name(version, judge)
        rows[name] = got
        judges[name] = score(items, keys, got, version, judge) | {
            "llm": run_llm(calls, len(items), catalog)
        }
        cost = sum((c.cost_usd for c in calls), Decimal(0))
        spent[name] = str(cost)
        left -= cost
        if usage_sink is not None:
            usage_sink.extend(calls)
    return {
        "label_source": LABEL_SOURCE,
        "item_set": item_set,
        "reminder_prompts": dict(sorted(Counter(k["reminder_prompt"] for k in keys).items())),
        "items": len(items),
        "designed": dict(sorted(Counter(designed.values()).items())),
        "target_kappa": TARGET_KAPPA,
        "judges": judges,
        "rows": rows,
        "cost_usd_this_run": spent,
    }


# ------------------------------------------------------------------ the report


def _f(x: Any) -> str:
    return "-" if x is None else f"{x:.2f}" if isinstance(x, float) else str(x)


def report_md(r: dict[str, Any], items: list[dict[str, Any]], keys: list[dict[str, Any]]) -> str:
    out = [
        "# Tone judge vs the designed labels (phase 4.2)",
        "",
        "> Both item sets are reported: the current one (production drafts from "
        "`collection_reminder@v2`) first, then the frozen first set (`collection_reminder@v1`), "
        "on which the v1 numbers were measured. The judge prompt is the same (`tone_judge@v1`).",
        "",
        "> Generated by `evals/collections_tone/run_tone.py --write` (replay). **The reference "
        "is the designed labels** (an injected flaw = `bad`, an unmodified production draft = "
        "`good`, by construction), **not human labels**; the human calibration is "
        "`evals/collections_tone/SPOTCHECK_20.csv`, still open. Classification of the "
        "disagreements: `evals/collections_tone/README.md`.",
        "",
        f"{r['items']} items ({', '.join(f'{k} {v}' for k, v in r['designed'].items())}), "
        f"target κ ≥ {r['target_kappa']:.2f}. κ 95% interval: percentile bootstrap "
        "(2,000 resamples, fixed seed); SE = the large-sample formula, a cross-check.",
        "",
        "| Run | κ | 95% CI (bootstrap) | 95% CI (SE) | Agreement | Precision bad | "
        "Recall bad | Prod. called bad | Cost (live) | p50 ms |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, j in r["judges"].items():
        b, s = j["kappa_ci95_bootstrap"], j["kappa_ci95_se"]
        out.append(
            f"| {name} | {_f(j['kappa'])} | {_f(b['low'])} to {_f(b['high'])} | "
            f"{_f(s['low'])} to {_f(s['high'])} | {_f(j['agreement'])} | "
            f"{_f(j['bad_precision'])} | {_f(j['bad_recall'])} | "
            f"{j['production']['called_bad']}/{j['production']['items']} | "
            f"${j['llm']['cost_usd_live']} | {_f(j['llm']['latency_ms']['p50'])} |"
        )
    out += [
        "",
        f"**Item set:** `{r['item_set']}` (base drafts: "
        + ", ".join(f"{k} {v}" for k, v in r["reminder_prompts"].items())
        + "; the flawed items are the frozen v1-based ones).",
    ]
    for set_name, p in r.get("previous_sets", {}).items():
        out += [
            "",
            f"### The previous set `{set_name}` (frozen, replayed; base drafts: "
            + ", ".join(f"{k} {v}" for k, v in p["reminder_prompts"].items())
            + ")",
            "",
            "| Run | κ | 95% CI (bootstrap) | Agreement | Precision bad | Recall bad | "
            "Prod. called bad | Step 3 κ | Disagreements |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for name, j in p["judges"].items():
            b = j["kappa_ci95_bootstrap"]
            out.append(
                f"| {name} | {_f(j['kappa'])} | {_f(b['low'])} to {_f(b['high'])} | "
                f"{_f(j['agreement'])} | {_f(j['bad_precision'])} | {_f(j['bad_recall'])} | "
                f"{j['production']['called_bad']}/{j['production']['items']} | "
                f"{_f(j['by_step']['final_notice']['kappa'])} | "
                f"{' '.join(j['disagreements'])} |"
            )
        out += [
            "",
            "| Run | Slice | Items | κ (" + set_name + ") | κ (" + r["item_set"] + ") | "
            "Agreement (" + set_name + ") | Agreement (" + r["item_set"] + ") |",
            "|---|---|---|---|---|---|---|",
        ]
        for name, j in r["judges"].items():
            old = p["judges"].get(name)
            if old is None:
                continue
            for group in ("by_language", "by_step"):
                for k, v in j[group].items():
                    o = old[group][k]
                    out.append(
                        f"| {name} | {k} | {v['items']} | {_f(o['kappa'])} | {_f(v['kappa'])} | "
                        f"{_f(o['agreement'])} | {_f(v['agreement'])} |"
                    )
    for name, j in r["judges"].items():
        c = j["confusion"]
        out += [
            "",
            f"## {name} ({j['prompt']}, model class `{j['model_class']}`)",
            "",
            "| | judge good | judge bad |",
            "|---|---|---|",
            f"| designed good | {c['reference_good']['judge_good']} | "
            f"{c['reference_good']['judge_bad']} |",
            f"| designed bad | {c['reference_bad']['judge_good']} | "
            f"{c['reference_bad']['judge_bad']} |",
            "",
            "| Slice | Items | Agreement | κ | Recall bad |",
            "|---|---|---|---|---|",
        ]
        slices = [*j["by_language"].items(), *j["by_step"].items()]
        slices.append(("without production final notices", j["without_production_final_notice"]))
        for k, v in slices:
            out.append(
                f"| {k} | {v['items']} | {_f(v['agreement'])} | {_f(v['kappa'])} | "
                f"{_f(v['bad_recall'])} |"
            )
        out += ["", "| Flaw | Severity | Detected |", "|---|---|---|"]
        for k, v in j["by_flaw"].items():
            out.append(f"| {k} | {v['severity']} | {v['detected']}/{v['items']} |")
        crit = ", ".join(f"{k} {v}" for k, v in j["criteria_failed"].items())
        out += ["", f"Criteria failed (all items): {crit}."]
        out += ["", "| Item | Lang | Step | Tier | Designed | Judge | Flaw | Judge's reason |"]
        out += ["|---|---|---|---|---|---|---|---|"]
        for d in disagreement_rows(items, keys, r["rows"][name]):
            why = d["failed"] or {"(all passed)": "; ".join(d["passed"].values())}
            text = " / ".join(f"{k}: {v}" for k, v in why.items()).replace("|", "/")
            out.append(
                f"| {d['id']} | {d['language']} | {d['step']} | {d['tier'] or 'none'} | "
                f"{d['designed']} | {d['judge']} | {d['flaw']} | {text} |"
            )
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument("--runs", help="e.g. v1_haiku,v1_sonnet (default: every recorded run)")
    parser.add_argument("--only", help="comma-separated item ids: a trial (writes nothing)")
    parser.add_argument("--budget", default=str(BUDGET_USD), help="USD left under the cap")
    parser.add_argument("--write", action="store_true", help=f"write {REPORT.name}")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    runs = list(RUNS)
    if args.runs:
        wanted = args.runs.split(",")
        runs = [(int(n.split("_")[0][1:]), n.split("_")[1]) for n in wanted]
        for _, judge in runs:
            if judge not in JUDGES:
                raise SystemExit(f"unknown judge {judge!r}: {', '.join(JUDGES)}")
    only = set(args.only.split(",")) if args.only else None
    calls: list[UsageRecord] = []
    r = asyncio.run(evaluate(LlmMode(args.mode), calls, runs, only, Decimal(args.budget)))
    skip = ("outcome_by_line", "by_flaw", "confusion", "llm")
    for name, j in r["judges"].items():
        print(name, json.dumps({k: v for k, v in j.items() if k not in skip}, indent=1))
    if args.mode == "record":
        total = sum((Decimal(v) for v in r["cost_usd_this_run"].values()), Decimal(0))
        print(f"live cost by run {r['cost_usd_this_run']}, total ${total} (cap ${args.budget})")
    if args.write and only is None:
        REPORT.parent.mkdir(exist_ok=True)
        REPORT.write_text(report_md(r, read_items(), read_keys()), encoding="utf-8", newline="\n")
        print(f"wrote {Path(REPORT).relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
