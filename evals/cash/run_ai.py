"""Cash matching eval, AI step (BUILD_GUIDE 2.4a; BLUEPRINT 8.3): the lines the rules can't decide.

    cd backend && uv run python ../evals/cash/run_ai.py                  # replay (free, offline)
    cd backend && uv run python ../evals/cash/run_ai.py --mode record    # real calls, costs money
    cd backend && uv run python ../evals/cash/run_ai.py --write          # also save the baseline

Same corpus and order as `run.py` (the rules eval): line by line in value-date order, the true
allocations applied after each line. When the rules return no proposal, the AI step runs
(`matching.ai.suggest`: the quarantined extractor, then `match_ambiguous`) through the real
gateway with in-memory stores (`llm.offline`) and a spending cap.

**What it reports**, over the lines the AI saw:
- `found`: lines that pay invoices where the AI proposed exactly the right allocations;
- `wrong`: proposals that would be wrong (a person would have to catch them);
- `honest_none`: lines that pay nothing where the AI correctly proposed nothing;
- `missed`: lines that pay invoices where the AI proposed nothing (left for a person);
- the model's stated confidence for each, for calibration in 2.4b. **None of it is used to
  auto-apply** (8.3): AI proposals always go to a person until 2.4b.

`record` calls the real provider once per new prompt and saves the answers as fixtures under
`backend/tests/fixtures/llm/`; `replay` (the default, and CI) uses only those, offline.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.config import load_settings
from cashflow.db.enums import LlmMode
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.matching import ai
from cashflow.matching.clean import find_payer
from cashflow.matching.rules import NoMatch, Proposal, decide

sys.path.insert(0, str(Path(__file__).parent))
import run as rules_eval  # the rules eval next door: same corpus, same order

BASELINE = rules_eval.ROOT / "evals" / "baselines" / "cash_ai.json"
TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000a1e7a")  # fixed: part of nothing secret
BUDGET_USD = Decimal("10")  # the agreed cap for one eval recording (20 Nov 2026)


def _context(book: Any, text: str | None, payer: str | None, amount: Decimal) -> ai.Context:
    master = json.loads((rules_eval.CORPUS / "master_data.json").read_text(encoding="utf-8"))
    rows = json.loads(
        (rules_eval.CORPUS / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8")
    )
    names = {uuid.uuid5(rules_eval.NS, c["code"]): c["name"] for c in master["customers"]}
    who = find_payer(text, payer, book.customers)
    possible = ([who.exact] if who.exact else []) + [c for c in who.candidates if c != who.exact]
    open_ = [i for i in book.invoices.values() if i.is_open and i.currency == "AED"]
    open_.sort(key=lambda i: (i.issue_date, i.number))
    return ai.Context(
        invoice_pattern=book.pattern,
        customer_names=names,
        possible_payers=possible,
        payer_invoices=[i for i in open_ if i.customer_id in possible][: ai.MAX_CANDIDATES],
        near_amount=[i for i in open_ if abs(i.open_amount - amount) <= amount * ai.NEAR_AMOUNT][
            : ai.MAX_CANDIDATES
        ],
        due_dates={
            uuid.uuid5(rules_eval.NS, r["invoice_number"]): dt.date.fromisoformat(r["due_date"])
            for r in rows
        },
    )


async def evaluate(mode: LlmMode) -> dict[str, Any]:
    # Replay needs no settings at all (CI has no .env); only a recording reads the API key.
    providers = providers_from_settings(load_settings()) if mode is not LlmMode.REPLAY else {}
    gateway, usage = offline_gateway(mode, dict(providers), BUDGET_USD)
    golden = json.loads(rules_eval.GOLDEN.read_text(encoding="utf-8"))
    expected = {
        (g["file"], g["line_no"]): {k: Decimal(v) for k, v in g["expect"].items()}
        for g in golden["lines"]
    }
    book = rules_eval.Book.load()
    results = []
    try:
        for file, line in rules_eval._lines():
            expect = expected[(file, line.line_no)]
            facts = book.facts(line.amount, line.currency, line.reference_text, line.payer_name)
            if isinstance(decide(facts), NoMatch):
                payment = ai.Payment(
                    line.amount, line.currency, line.value_date, line.reference_text or ""
                )
                ctx = _context(book, line.reference_text, line.payer_name, line.amount)
                got = await ai.suggest(gateway, TENANT, payment, facts, ctx, "eval-cash-ai")
                alloc = (
                    {a.invoice.number: a.amount for a in got.allocations}
                    if isinstance(got, Proposal)
                    else {}
                )
                results.append(
                    {
                        "file": file,
                        "line_no": line.line_no,
                        "amount": f"{line.amount:.2f}",
                        "expect": {k: f"{v:.2f}" for k, v in expect.items()},
                        "got": {k: f"{v:.2f}" for k, v in alloc.items()},
                        "confidence": str(got.confidence) if isinstance(got, Proposal) else "0",
                        "reason": got.reason,
                    }
                )
            book.apply(expect)
    finally:
        for p in providers.values():
            await p.aclose()

    def kind(r: dict[str, Any]) -> str:
        if r["got"]:
            return "found" if r["got"] == r["expect"] else "wrong"
        return "missed" if r["expect"] else "honest_none"

    counts = {
        k: sum(1 for r in results if kind(r) == k)
        for k in ("found", "wrong", "honest_none", "missed")
    }
    return {
        "prompt": str(ai.MATCH_PROMPT),
        "task": ai.MATCH_TASK.value,
        "lines_seen_by_ai": len(results),
        **counts,
        "cost_usd_this_run": str(usage.cost_usd),
        "results": [r | {"outcome": kind(r)} for r in results],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument("--write", action="store_true", help="save evals/baselines/cash_ai.json")
    args = parser.parse_args()
    report = asyncio.run(evaluate(LlmMode(args.mode)))
    for r in report["results"]:
        print(
            f"{r['outcome']:<11} {r['file']:<28} #{r['line_no']:<2} {r['amount']:>12} "
            f"conf {r['confidence']:<5} {r['got'] or '-'}  | {r['reason'][:90]}"
        )
    baseline = {k: v for k, v in report.items() if k not in ("results", "cost_usd_this_run")}
    print(json.dumps(baseline, indent=2), f"\ncost of this run: ${report['cost_usd_this_run']}")
    if args.write:
        BASELINE.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
