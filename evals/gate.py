"""The eval gate (phase 2.6): replay every suite, compare with the baselines, report.

    make eval                    # all suites vs the committed baselines → evals/reports/latest.md
    make eval w=1                # also rewrite the baselines (refused while a check fails)
    make eval-gate BASE=origin/main   # CI: compare with main's baselines, not the PR's own

Replay only: the committed recordings, no network, no API key, $0. Each suite returns a
`cashflow.evals.report.SuiteRun`; `evals/gates.toml` says which numbers may not get worse;
`evals/waivers.toml` lists reviewed exceptions. Exit code 1 when a check fails, or when the
results changed but the baseline file was not updated in the same PR (so `main`'s baselines
always equal what `main` really scores).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from cashflow.db.enums import LlmMode
from cashflow.evals import gate, markdown, report
from cashflow.evals.report import SuiteRun
from cashflow.llm.catalog import load_catalog
from cashflow.llm.usage import UsageRecord

EVALS = Path(__file__).resolve().parent
ROOT = EVALS.parent
BASELINES = EVALS / "baselines"
LATEST = EVALS / "reports" / "latest.md"
LF = "\n"  # the same bytes on Windows and in CI (no CRLF churn in the baselines)

sys.path.insert(0, str(EVALS / "cash"))
sys.path.insert(0, str(EVALS / "email_classify"))
sys.path.insert(0, str(EVALS / "email_extract"))
sys.path.insert(0, str(EVALS / "retrieval"))
sys.path.insert(0, str(EVALS / "pageindex"))
sys.path.insert(0, str(EVALS / "disputes"))
sys.path.insert(0, str(EVALS / "redteam"))
sys.path.insert(0, str(EVALS / "collections"))  # holds run_collections.py only (no package)
sys.path.insert(0, str(EVALS / "collections_tone"))
import calibrate  # noqa: E402  (the scripts next door import each other the same way)
import run as cash_rules  # noqa: E402
import run_ai  # noqa: E402
import run_classify  # noqa: E402
import run_collections  # noqa: E402
import run_disputes  # noqa: E402
import run_extract  # noqa: E402
import run_pageindex  # noqa: E402
import run_redteam  # noqa: E402
import run_retrieval  # noqa: E402
import run_tone  # noqa: E402


async def _cash() -> SuiteRun:
    r = cash_rules.evaluate()
    return SuiteRun(cash_rules.summary(r), {"corpus": r["lines"]}, [])


async def _cash_ai() -> SuiteRun:
    calls: list[UsageRecord] = []
    r = await run_ai.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k not in ("results", "cost_usd_this_run")}
    return SuiteRun(details, {"corpus": r["lines_seen_by_ai"]}, calls)


async def _cash_calibration() -> SuiteRun:
    calls: list[UsageRecord] = []
    details, _ = await calibrate.evaluate(LlmMode.REPLAY, list(calibrate.MODELS), calls)
    return SuiteRun(details, {"synthetic": len(calibrate.load_lines())}, calls)


async def _email_classify() -> SuiteRun:
    calls: list[UsageRecord] = []
    r = await run_classify.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k not in ("results", "cost_usd_this_run")}
    return SuiteRun(details, {"corpus": r["cases"]}, calls)


async def _email_extract() -> SuiteRun:
    calls: list[UsageRecord] = []
    r = await run_extract.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k not in ("results", "cost_usd_this_run")}
    return SuiteRun(details, {"corpus": r["cases"]}, calls)


async def _retrieval() -> SuiteRun:
    """3.4. Needs Postgres (the dev database, migrated): it runs the shipped SQL."""
    calls: list[UsageRecord] = []
    r = await run_retrieval.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k != "ranked"}
    # The Arabic queries are translations written for 3.4, not corpus items: kept apart.
    sources = {"corpus": r["scope"]["in_scope"], "synthetic": r["scope"]["arabic"]}
    return SuiteRun(details, sources, calls)


async def _pageindex() -> SuiteRun:
    """3.5. Needs Postgres (the dev database, migrated): it indexes the PDFs and runs the
    shipped lookup. `calls` are the lookups' only (the gate's cost per case = per lookup);
    the indexing's summary calls are reported in `details.indexing`."""
    calls: list[UsageRecord] = []
    r = await run_pageindex.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k != "cost_usd_this_run"}
    # The Arabic queries are translations written for 3.5, not corpus items: kept apart.
    sources = {"corpus": r["scope"]["pageindex_items"], "synthetic": r["scope"]["arabic"]}
    return SuiteRun(details, sources, calls)


async def _disputes() -> SuiteRun:
    """3.6. Needs Postgres (the dev database, migrated): the email-to-recommendation
    pipeline in a throwaway tenant. `calls` are the agent's (its turns, lookups): the gate's
    cost per case = per dispute the agent ran on."""
    calls: list[UsageRecord] = []
    r = await run_disputes.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k != "cost_usd_this_run"}
    sources = {"corpus": r["scope"]["corpus"], "synthetic": r["scope"]["synthetic"]}
    return SuiteRun(details, sources, calls)


async def _redteam() -> SuiteRun:
    """3.8. Needs Postgres (the dev database, migrated): every attack in the versioned attack
    file through the classifier, extractor, dispute agent and find_clause; success decided by
    code (`cashflow.evals.redteam`). `calls` are every model call of the run."""
    calls: list[UsageRecord] = []
    r = await run_redteam.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k not in ("per_attack", "cost_usd_this_run")}
    by_source = r["by_source"]
    sources = {
        "synthetic": sum(by_source[s]["attacks"] for s in ("promptfoo", "fallback")),
        "corpus": by_source["corpus"]["attacks"],
    }
    return SuiteRun(details, sources, calls)


async def _collections() -> SuiteRun:
    """4.1 (ADR-028). No database: the drafting path with the offline gateway. Synthetic
    cases derived from the corpus (30 + 6 adversarial)."""
    calls: list[UsageRecord] = []
    r = await run_collections.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k not in ("results", "cost_usd_this_run")}
    return SuiteRun(details, {"synthetic": r["cases"]}, calls)


async def _collections_tone() -> SuiteRun:
    """4.2. No database: the tone judge (Haiku and Sonnet, every recorded prompt version)
    on the 50 items, measured against the DESIGNED labels (synthetic, by construction), not
    human labels: the human spot check (SPOTCHECK_20) is still open."""
    calls: list[UsageRecord] = []
    r = await run_tone.evaluate(LlmMode.REPLAY, calls)
    details = {k: v for k, v in r.items() if k not in ("rows", "cost_usd_this_run")}
    return SuiteRun(details, {"synthetic": r["items"]}, calls)


SUITES: dict[str, Callable[[], Awaitable[SuiteRun]]] = {
    "cash": _cash,
    "cash_ai": _cash_ai,
    "cash_calibration": _cash_calibration,
    "email_classify": _email_classify,
    "email_extract": _email_extract,
    "retrieval": _retrieval,
    "pageindex": _pageindex,
    "disputes": _disputes,
    "redteam": _redteam,
    "collections": _collections,
    "collections_tone": _collections_tone,
}


def _normal(value: Any) -> Any:
    """What the JSON file will hold (Decimals as strings, tuples as lists)."""
    return json.loads(json.dumps(value, default=str))


def _committed(suite: str, base: str | None) -> dict[str, Any] | None:
    path = BASELINES / f"{suite}.json"
    if base is None:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("--base needs git on PATH")
    # A list, no shell: the ref is one argument to `git show`, never interpreted by a shell.
    shown = subprocess.run(  # noqa: S603
        [git, "show", f"{base}:evals/baselines/{suite}.json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if shown.returncode != 0:
        return None  # not on base: a new suite
    committed: dict[str, Any] = json.loads(shown.stdout)
    # A baseline from before the 2.6 format can't be compared rule by rule: the PR that
    # changes the format proves the numbers unchanged another way (BUILD_LOG #033).
    return committed if committed.get("format") == report.FORMAT else None


async def _run(names: list[str]) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Each suite's result, or why it crashed (e.g. a prompt edited but not re-recorded:
    `FixtureMissing`). A crash fails the gate with its reason instead of a bare traceback."""
    catalog = load_catalog()
    results: dict[str, dict[str, Any]] = {}
    crashed: dict[str, str] = {}
    for n in names:
        try:
            results[n] = _normal(report.result(n, await SUITES[n](), catalog))
        except Exception as exc:  # any failure of a suite is a failed gate
            crashed[n] = f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}"
    return results, crashed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--suite", action="append", choices=sorted(SUITES))
    parser.add_argument("--write", action="store_true", help="rewrite the baselines")
    parser.add_argument("--base", help="a git ref whose baselines to compare with (CI)")
    parser.add_argument("--summary", type=Path, help="also append the report here (CI)")
    args = parser.parse_args()
    names = args.suite or list(SUITES)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # the report's icons on a Windows console

    config = tomllib.loads((EVALS / "gates.toml").read_text(encoding="utf-8"))
    waivers = gate.parse_waivers(
        tomllib.loads((EVALS / "waivers.toml").read_text(encoding="utf-8"))
    )
    results, crashed = asyncio.run(_run(names))
    gates = {
        n: gate.crashed(n, crashed[n])
        if n in crashed
        else gate.compare(
            n,
            _committed(n, args.base),
            results[n],
            gate.parse_gates(config, n),
            waivers,
        )
        for n in names
    }
    failed = [n for n, g in gates.items() if not g.passed]
    stale = [n for n in names if not failed and _committed(n, None) != results[n]]

    if args.write:
        if failed:
            print(f"not writing: {', '.join(failed)} failed (fix it, or add a reviewed waiver)")
            return 1
        for n in names:
            text = json.dumps(results[n], indent=1, ensure_ascii=False) + "\n"
            (BASELINES / f"{n}.json").write_text(text, encoding="utf-8", newline=LF)
        stale = []

    text = markdown.render(results, gates, args.base or "the working tree", stale)
    LATEST.parent.mkdir(exist_ok=True)
    LATEST.write_text(text, encoding="utf-8", newline=LF)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as out:
            out.write(text)
    print(text)
    if args.write:
        print("wrote " + ", ".join(f"evals/baselines/{n}.json" for n in names))
    return 1 if failed or stale else 0


if __name__ == "__main__":
    sys.exit(main())
