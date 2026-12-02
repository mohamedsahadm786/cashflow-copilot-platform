"""The human spot check (phase 4.2, part 2): 20 of the 50 tone items, for a person to label.

    make tone-spotcheck-check        # SPOTCHECK_20.csv: exit 0 only when all 20 are valid
    make tone-spotcheck-import-md    # SPOTCHECK_20.md's label/reason lines → the CSV, then check
    make tone-spotcheck-score        # once labelled: human vs each judge, human vs designed ($0)
    uv run python ../evals/collections_tone/spotcheck.py write   # (from backend/) the sheet

The judge was measured against the DESIGNED labels (`run_tone.py`): by construction, not by
a person. This sheet is the human calibration that is still open: a **stratified, seeded**
subset (`PLAN`: both languages, every step, half with an injected flaw; within each
stratum a seeded draw, `SEED`), **blind** (the same columns as `LABEL_SHEET.csv`: no key,
no judge output). The selection reads the keys only to stratify; nothing on the sheet
says which items are flawed.

Scoring (`score`) replays every recorded judge run ($0, offline) and reports, on the 20:
human vs judge (κ with the bootstrap interval, agreement, precision / recall for `bad`)
and human vs designed (how far "by construction" is from a person).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import random
import sys
from typing import Any

from cashflow.db.enums import LlmMode
from run_tone import RUNS, designed_labels, evaluate, run_name
from tone_items import (
    HERE,
    LabelReport,
    check_labels,
    labels_from_md,
    read_items,
    read_keys,
    read_sheet,
    sheet_csv,
    sheet_md,
)
from tone_metrics import agreement_block, kappa_bootstrap_interval

SPOT_CSV = HERE / "SPOTCHECK_20.csv"
SPOT_MD = HERE / "SPOTCHECK_20.md"
SEED = 20261203  # the draw's seed: fixed, so the 20 never change
# (language, step) → (items with an injected flaw, production drafts). 12 English + 8
# Arabic (the 30/20 split of the 50), every step in both, 10 flawed + 10 production.
PLAN: dict[tuple[str, str], tuple[int, int]] = {
    ("en", "friendly"): (2, 2),
    ("en", "firm"): (2, 2),
    ("en", "final_notice"): (2, 2),
    ("ar", "friendly"): (2, 1),
    ("ar", "firm"): (1, 2),
    ("ar", "final_notice"): (1, 1),
}
N_SPOT = sum(a + b for a, b in PLAN.values())

MD_HEADER = """# Tone spot check ({n} of the 50 items)

**The CSV (`SPOTCHECK_20.csv`) is the source of truth.** You may fill this file instead (in
VS Code): write `good` or `bad` after `label:`, and for `bad` one line after `reason:`. Then
run `make tone-spotcheck-import-md` (copies your labels into the CSV and checks them).

Read `RUBRIC.md` first. About 45 seconds per item. Judge the tone only: the facts are
already checked. Step 1 = friendly, 2 = firm, 3 = final notice; tier Hot = a key account.
Don't open `item_keys.jsonl`, the judge report or the README's results before you finish.

"""


def select(items: list[dict[str, Any]], keys: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The 20 items, in id order. Same items + keys → the same 20 (seeded per stratum)."""
    origin = {k["id"]: k["origin"] for k in keys}
    rng = random.Random(SEED)  # noqa: S311  (a reproducible draw, not a secret)
    chosen: set[str] = set()
    for (lang, step), (n_flawed, n_prod) in PLAN.items():
        for kind, n in (("flawed", n_flawed), ("production", n_prod)):
            pool = sorted(
                it["id"]
                for it in items
                if it["language"] == lang and it["step_name"] == step and origin[it["id"]] == kind
            )
            if len(pool) < n:
                raise ValueError(f"{lang}/{step}: {len(pool)} {kind} items, the plan needs {n}")
            rng.shuffle(pool)
            chosen.update(pool[:n])
    return [it for it in items if it["id"] in chosen]


def selected() -> list[dict[str, Any]]:
    return select(read_items(), read_keys())


def write() -> None:
    if SPOT_CSV.exists():
        rows, _ = read_sheet(SPOT_CSV.read_bytes())
        if any(r["label"].strip() or r["reason"].strip() for r in rows):
            raise SystemExit(f"{SPOT_CSV.name} already holds labels: refusing to overwrite them")
    items = selected()
    SPOT_CSV.write_bytes(sheet_csv(items).encode("utf-8-sig"))
    SPOT_MD.write_text(sheet_md(items, header=MD_HEADER), encoding="utf-8", newline="\n")


def check_sheet(data: bytes, items: list[dict[str, Any]]) -> LabelReport:
    """Like `make tone-labels-check`, on the 20: every chosen id once and no other, texts
    unchanged, `good` / `bad`, a reason for every `bad`."""
    rows, errors = read_sheet(data)
    if errors:
        return LabelReport(errors, 0, len(items), {})
    return check_labels(rows, items)


def human_labels(data: bytes) -> dict[str, str]:
    rows, _ = read_sheet(data)
    return {r["id"].strip(): r["label"].strip().lower() for r in rows}


def score_against(
    human: dict[str, str],
    designed: dict[str, str],
    judges: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """Human vs each judge run, and human vs designed, on the items the human labelled."""
    ids = sorted(human)
    ref = [human[i] for i in ids]

    def pair(other: dict[str, str]) -> dict[str, Any]:
        got = [other[i] for i in ids]
        block = agreement_block(ref, got)
        return block | {
            "kappa_ci95_bootstrap": kappa_bootstrap_interval(ref, got),
            "disagreements": [i for i in ids if human[i] != other[i]],
        }

    return {
        "items": len(ids),
        "human": {"good": ref.count("good"), "bad": ref.count("bad")},
        "vs_designed": pair(designed),
        "vs_judge": {name: pair(labels) for name, labels in judges.items()},
    }


def score() -> int:
    items = selected()
    data = SPOT_CSV.read_bytes()
    report = check_sheet(data, items)
    if not report.ok:
        for e in report.errors[:40]:
            print(f"  - {e}")
        print("NOT READY: label all 20 first (make tone-spotcheck-check)")
        return 1
    human = human_labels(data)
    r = asyncio.run(evaluate(LlmMode.REPLAY, None, RUNS, set(human)))
    judges = {run_name(v, j): r["judges"][run_name(v, j)]["outcome_by_line"] for v, j in RUNS}
    result = score_against(human, designed_labels(read_keys()), judges)
    print(json.dumps(result, indent=1))
    return 0


def import_md() -> int:
    items = selected()
    labels = labels_from_md(SPOT_MD.read_text(encoding="utf-8"))
    unknown = sorted(set(labels) - {it["id"] for it in items})
    if unknown:
        print(f"{SPOT_MD.name} has ids that are not in the spot check: {', '.join(unknown)}")
        return 1
    rows, errors = read_sheet(SPOT_CSV.read_bytes()) if SPOT_CSV.exists() else ([], [])
    in_csv = {r["id"].strip() for r in rows if r["label"].strip() or r["reason"].strip()}
    clash = sorted(i for i in in_csv if labels.get(i, ("", ""))[0] == "")
    if errors or clash:
        print(f"{SPOT_CSV.name} already holds labels the .md doesn't: fill one sheet only")
        return 1
    SPOT_CSV.write_bytes(sheet_csv(items, labels).encode("utf-8-sig"))
    print(f"copied {sum(1 for v in labels.values() if v[0])} labels into {SPOT_CSV.name}")
    return 0


def check() -> int:
    report = check_sheet(SPOT_CSV.read_bytes(), selected())
    for e in report.errors[:40]:
        print(f"  - {e}")
    if len(report.errors) > 40:
        print(f"  … and {len(report.errors) - 40} more")
    counts = ", ".join(f"{k} {v}" for k, v in report.counts.items())
    print(f"{report.labelled}/{report.total} labelled ({counts or 'none'})")
    print("OK: ready for make tone-spotcheck-score" if report.ok else "NOT READY")
    return 0 if report.ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["check", "import-md", "score", "write"])
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "write":
        write()
        print(f"wrote {SPOT_CSV.name}, {SPOT_MD.name}")
        return 0
    if args.command == "score":
        return score()
    if args.command == "import-md" and import_md() != 0:
        return 1
    return check()


if __name__ == "__main__":
    sys.exit(main())
