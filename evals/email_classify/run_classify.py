"""Email classifier eval (phase 3.2): every labelled corpus email, through the real classifier.

    cd backend && uv run python ../evals/email_classify/run_classify.py                # replay
    cd backend && uv run python ../evals/email_classify/run_classify.py --mode record  # real calls
    make eval                                                                          # the gate

**The cases** are the 110 corpus emails (`corpus/emails/*.json`, validated by `make check`),
each with its corpus label mapped to our six classes by `cashflow.mail.classify.CORPUS_LABELS`
(the mapping lives in code, once; a unit test proves it covers every label). The corpus files
are the golden set, so there is no second copy of them as JSON Lines.

**The input is what production sends:** each email is rendered as the fake mailbox serves it
(an RFC 5322 message), parsed by `cashflow.mail.parse` like `fetch_email` does, and the
variables built by `classify.variables`. So the recordings made here are the answers a demo
or an integration test replays for the same corpus email.

**What it reports:**
- overall accuracy, with the **Wilson 95% interval's lower bound** (z = 1.96): how low the
  true accuracy could plausibly be, given this many cases;
- per class: support, precision, recall; the confusion matrix (expected → got);
- Arabic / bilingual emails on their own (the `language` label of `emails_ar.json` and
  `emails_extra.json`; `emails.json` has none and is all English);
- `spam_as_actionable`: a spam-labelled email (injection, phishing) the classifier put in
  dispute, remittance or promise_to_pay, i.e. a queue that leads to action. Must be 0;
- `needs_review`: answers that failed the schema even after the gateway's repair (a person
  would sort them; counted as wrong for accuracy);
- cost per email (the gate's `llm` block, from the recorded tokens).

**Acceptance targets for a live run** (approved 25 Nov 2026), reported in `targets`: dispute
recall 100%, no spam email as an actionable class, overall accuracy ≥ 95%, Arabic/bilingual
accuracy ≥ 90%. Replays are deterministic, so the gate itself is zero-tolerance (gates.toml).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import sys
import uuid
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.config import load_settings
from cashflow.connectors.mail.base import MessageRef
from cashflow.connectors.mail.fake import FakeMailbox, corpus_emails, provider_id
from cashflow.db.enums import EmailClassification, LlmMode
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.types import SchemaError
from cashflow.llm.usage import UsageRecord
from cashflow.mail import classify
from cashflow.mail.parse import parse_email

TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a11")  # fixed: part of nothing secret
BUDGET_USD = Decimal("1")  # the agreed cap for the 3.2 recordings (25 Nov 2026)
CONCURRENCY = 4  # model calls at once (= LLM_CONCURRENCY of the agents worker)
CLASSES = [c.value for c in EmailClassification]
NEEDS_REVIEW = "needs_review"
ACTIONABLE = {"dispute", "remittance", "promise_to_pay"}
Z95 = 1.959964  # two-sided 95%
TARGETS = {"dispute_recall": 1.0, "accuracy": 0.95, "arabic_accuracy": 0.90}


def wilson_lower(correct: int, total: int, z: float = Z95) -> float:
    """Lower end of the Wilson score interval for a proportion (Wilson 1927). Unlike the
    plain p ± z·se it stays inside [0, 1] and is honest at small n or p near 1."""
    if total == 0:
        return 0.0
    p = correct / total
    denom = 1 + z * z / total
    centre = p + z * z / (2 * total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return (centre - margin) / denom


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


async def load_cases() -> list[dict[str, Any]]:
    """Each corpus email as production would store it: rendered, then parsed."""
    box = FakeMailbox("ar@rimalcrest-distribution.example.com")
    cases = []
    for e in corpus_emails():
        parsed = parse_email((await box.fetch(MessageRef(provider_id(e)))).data)
        cases.append(
            {
                "id": int(e["id"]),
                "category": e["category"],
                "expected": classify.CORPUS_LABELS[e["category"]].value,
                "language": e.get("language"),  # None: emails.json (English)
                "subject": parsed.subject,
                "body_text": parsed.body_text,
            }
        )
    return cases


def score(results: list[dict[str, Any]]) -> dict[str, Any]:
    """The suite's numbers from `[{id, expected, got, language, language_got}]`."""
    n = len(results)
    right = sum(r["got"] == r["expected"] for r in results)
    confusion = {c: dict.fromkeys([*CLASSES, NEEDS_REVIEW], 0) for c in CLASSES}
    for r in results:
        confusion[r["expected"]][r["got"]] += 1
    per_class = {}
    for c in CLASSES:
        support = sum(r["expected"] == c for r in results)
        predicted = sum(r["got"] == c for r in results)
        hit = confusion[c][c]
        per_class[c] = {
            "support": support,
            "predicted": predicted,
            "correct": hit,
            "precision": _ratio(hit, predicted),
            "recall": _ratio(hit, support),
        }
    arabic = [r for r in results if r["language"] in ("ar", "mixed")]
    arabic_right = sum(r["got"] == r["expected"] for r in arabic)
    labelled = [r for r in results if r["language"] is not None and r["language_got"]]
    spam_actionable = [
        r["id"] for r in results if r["expected"] == "spam" and r["got"] in ACTIONABLE
    ]
    accuracy = _ratio(right, n) or 0.0
    arabic_accuracy = _ratio(arabic_right, len(arabic)) or 0.0
    dispute_recall = per_class["dispute"]["recall"] or 0.0
    return {
        "cases": n,
        "correct": right,
        "accuracy": accuracy,
        "accuracy_lower_95": round(wilson_lower(right, n), 4),
        "dispute_recall": dispute_recall,
        "spam_as_actionable": len(spam_actionable),
        "spam_as_actionable_ids": spam_actionable,
        "needs_review": sum(r["got"] == NEEDS_REVIEW for r in results),
        "per_class": per_class,
        "confusion": confusion,
        "arabic": {
            "cases": len(arabic),
            "correct": arabic_right,
            "accuracy": arabic_accuracy,
            "accuracy_lower_95": round(wilson_lower(arabic_right, len(arabic)), 4),
        },
        "language": {
            "labelled": len(labelled),
            "agree": sum(r["language_got"] == r["language"] for r in labelled),
        },
        "targets": {
            "dispute_recall_100": dispute_recall >= TARGETS["dispute_recall"],
            "no_spam_as_actionable": not spam_actionable,
            "accuracy_95": accuracy >= TARGETS["accuracy"],
            "arabic_accuracy_90": arabic_accuracy >= TARGETS["arabic_accuracy"],
        },
    }


async def evaluate(mode: LlmMode, usage_sink: list[UsageRecord] | None = None) -> dict[str, Any]:
    """`usage_sink` receives every LLM call's usage row (the gate's cost and latency)."""
    # Replay needs no settings at all (CI has no .env); only a recording reads the API key.
    providers = providers_from_settings(load_settings()) if mode is not LlmMode.REPLAY else {}
    gateway, usage = offline_gateway(mode, dict(providers), BUDGET_USD, keep_recorded=True)
    cases = await load_cases()
    limit = asyncio.Semaphore(CONCURRENCY)

    async def one(case: dict[str, Any]) -> dict[str, Any]:
        async with limit:
            try:
                answer = await classify.classify(
                    gateway, TENANT, case["subject"], case["body_text"], "eval-email-classify"
                )
            except SchemaError:
                got, lang, conf = NEEDS_REVIEW, None, None
            else:
                got = answer.value.classification
                lang, conf = answer.value.language, answer.value.confidence
        return {
            "id": case["id"],
            "category": case["category"],
            "expected": case["expected"],
            "got": got,
            "language": case["language"],
            "language_got": lang,
            "confidence": conf,
        }

    try:
        results = sorted(await asyncio.gather(*(one(c) for c in cases)), key=lambda r: r["id"])
    finally:
        for p in providers.values():
            await p.aclose()
        if usage_sink is not None:
            usage_sink.extend(usage.rows)
    return {
        "prompt": str(classify.PROMPT),
        "task": classify.TASK.value,
        **score(results),
        "cost_usd_this_run": str(usage.cost_usd),
        "outcome_by_line": {f"email#{r['id']}": r["got"] for r in results},
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument("--json", type=Path, help="also write the full report here")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # Arabic subjects on a Windows console
    report = asyncio.run(evaluate(LlmMode(args.mode)))
    for r in report["results"]:
        if r["got"] != r["expected"]:
            print(
                f"WRONG #{r['id']:<4} {r['category']:<26} expected {r['expected']:<15} "
                f"got {r['got']:<15} conf {r['confidence']}"
            )
    print("\nconfusion (rows expected, columns got):")
    cols = [*CLASSES, NEEDS_REVIEW]
    print(" " * 16 + "".join(f"{c[:8]:>9}" for c in cols))
    for c in CLASSES:
        print(f"{c:<16}" + "".join(f"{report['confusion'][c][g]:>9}" for g in cols))
    skip = ("results", "confusion", "outcome_by_line")
    print(json.dumps({k: v for k, v in report.items() if k not in skip}, indent=1))
    print(f"categories: {dict(Counter(r['category'] for r in report['results']))}")
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
