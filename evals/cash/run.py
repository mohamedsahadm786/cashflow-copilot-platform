"""Cash matching eval: the rules against the golden set (BUILD_GUIDE 1.8 step 5, BLUEPRINT 8.4).

    cd backend && uv run python ../evals/cash/run.py            # print the report
    cd backend && uv run python ../evals/cash/run.py --write    # also save the baseline

**What it does.** Reads the 13 corpus bank files with the real parsers, and the corpus
customers (with their aliases) and 100 invoices. Then, line by line in value-date order, it
asks `matching.rules.decide()` and compares the answer with `golden.json`. After each line it
applies the **true** allocations, so one wrong answer doesn't spoil the lines after it.

**What it reports**, for each threshold t (a proposal at or above t would be auto-applied):
- `precision`: of the lines that would be auto-applied, how many were exactly right
  (the same invoices **and** amounts);
- `recall`: of the lines that pay invoices, how many would be auto-applied correctly;
- `precision_lower_95`: the exact one-sided 95% lower bound for the precision (Clopper-
  Pearson). 12 out of 12 right is a precision of 1.00, but it only **proves** 0.78. The
  threshold rule in 8.4 ("precision >= 0.99") needs this bound, not the point value, and a
  bound of 0.99 needs about 300 right in a row. 39 lines can't prove it, so the threshold stays
  at the default 0.98 until the corrections (8.4) grow the set.

Also: every proposal regardless of threshold (`proposals_correct` is what a reviewer sees as
the first suggestion) and the lines where any proposal would be wrong.

The same numbers are the baseline in `evals/baselines/cash.json`; a unit test fails when a
change makes precision or recall worse.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.bankfiles import parse_bank_file
from cashflow.db.enums import Direction, InvoiceStatus
from cashflow.matching.clean import CustomerNames, find_invoice_refs, find_payer
from cashflow.matching.rules import InvoiceFacts, MatchFacts, NoMatch, Proposal, decide

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "corpus"
GOLDEN = Path(__file__).with_name("golden.json")
BASELINE = ROOT / "evals" / "baselines" / "cash.json"
THRESHOLDS = ("0.85", "0.90", "0.93", "0.95", "0.97", "0.98", "0.99")
CENT = Decimal("0.01")
NS = uuid.UUID("6f1c2d6e-0000-4000-8000-00000000ca5e")  # stable ids for the corpus rows


@dataclass
class Book:
    """The corpus ERP in memory: customers and invoices, updated as payments are applied."""

    pattern: str
    customers: list[CustomerNames]
    invoices: dict[str, InvoiceFacts]

    @classmethod
    def load(cls) -> Book:
        master = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
        rows = json.loads((CORPUS / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8"))
        ids = {c["code"]: uuid.uuid5(NS, c["code"]) for c in master["customers"]}
        customers = [
            CustomerNames.of(ids[c["code"]], c["name"], c["aliases"]) for c in master["customers"]
        ]
        invoices = {}
        for r in rows:
            paid = r["status_label"] == "paid"
            invoices[r["invoice_number"]] = InvoiceFacts(
                id=uuid.uuid5(NS, r["invoice_number"]),
                number=r["invoice_number"],
                customer_id=ids[r["customer_code"]],
                currency=r["currency"],
                issue_date=dt.date.fromisoformat(r["issued_date"]),
                open_amount=Decimal(0) if paid else Decimal(str(r["amount_aed"])).quantize(CENT),
                status=InvoiceStatus.PAID if paid else InvoiceStatus.OPEN,
            )
        return cls(master["tenant"]["invoice_number_pattern"], customers, invoices)

    def facts(
        self, amount: Decimal, currency: str, text: str | None, payer: str | None
    ) -> MatchFacts:
        refs = find_invoice_refs(text, self.pattern)
        referenced = [self.invoices[n] for n in refs.numbers if n in self.invoices]
        unresolved = [n for n in refs.numbers if n not in self.invoices]
        for serial in refs.short_serials:
            hits = [i for i in self.invoices.values() if i.number.endswith(f"-{serial}")]
            if len(hits) == 1 and hits[0] not in referenced:
                referenced.append(hits[0])
            elif len(hits) != 1:
                unresolved.append(f"...{serial}")
        who = find_payer(text, payer, self.customers)
        open_ = [i for i in self.invoices.values() if i.is_open and i.currency == "AED"]
        return MatchFacts(
            amount=amount,
            currency=currency,
            tenant_currency="AED",
            fee_tolerance=Decimal("0.00"),
            referenced=tuple(referenced),
            payer=who.exact,
            payer_candidates=who.candidates,
            payer_open=tuple(i for i in open_ if i.customer_id == who.exact),
            same_amount=tuple(i for i in open_ if i.open_amount == amount),
            unresolved_refs=tuple(unresolved),
        )

    def apply(self, expect: dict[str, Decimal]) -> None:
        for number, amount in expect.items():
            inv = self.invoices[number]
            left = inv.open_amount - amount
            if left < 0:
                raise ValueError(f"the golden set over-pays {number}")
            status = InvoiceStatus.PAID if left == 0 else InvoiceStatus.PARTIALLY_PAID
            self.invoices[number] = InvoiceFacts(
                inv.id, inv.number, inv.customer_id, inv.currency, inv.issue_date, left, status
            )


def lower_bound_95(correct: int, total: int) -> float:
    """Exact one-sided 95% Clopper-Pearson lower bound for a proportion correct/total."""
    if total == 0 or correct == 0:
        return 0.0
    if correct == total:
        return float(0.05 ** (1 / total))

    def tail(p: float) -> float:  # P(X >= correct) for X ~ Binomial(total, p)
        return sum(
            math.comb(total, k) * p**k * (1 - p) ** (total - k) for k in range(correct, total + 1)
        )

    lo, hi = 0.0, 1.0
    for _ in range(60):  # bisection: tail() grows with p
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if tail(mid) < 0.05 else (lo, mid)
    return lo


def _lines() -> list[tuple[str, Any]]:
    out = []
    for path in sorted((CORPUS / "bank_statements").iterdir()):
        for line in parse_bank_file(path.read_bytes()).lines:
            if line.direction is Direction.CREDIT:
                out.append((path.name, line))
    return sorted(out, key=lambda x: (x[1].value_date, x[0], x[1].line_no))


def evaluate() -> dict[str, Any]:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    expected = {
        (g["file"], g["line_no"]): {k: Decimal(v) for k, v in g["expect"].items()}
        for g in golden["lines"]
    }
    book = Book.load()
    results = []
    lines = _lines()
    if {(f, ln.line_no) for f, ln in lines} != set(expected):
        raise ValueError("golden.json doesn't list exactly the corpus credit lines")
    for file, line in lines:
        expect = expected[(file, line.line_no)]
        facts = book.facts(line.amount, line.currency, line.reference_text, line.payer_name)
        decision = decide(facts)
        got = (
            {a.invoice.number: a.amount for a in decision.allocations}
            if isinstance(decision, Proposal)
            else {}
        )
        results.append(
            {
                "file": file,
                "line_no": line.line_no,
                "amount": f"{line.amount:.2f}",
                "expect": {k: f"{v:.2f}" for k, v in expect.items()},
                "got": {k: f"{v:.2f}" for k, v in got.items()},
                "method": decision.method if isinstance(decision, Proposal) else None,
                "confidence": f"{decision.confidence}" if isinstance(decision, Proposal) else None,
                "correct": got == expect,
                "reason": decision.reason,
                "candidates": [i.number for i in decision.candidates]
                if isinstance(decision, NoMatch)
                else [],
            }
        )
        book.apply(expect)

    paying = sum(1 for r in results if r["expect"])
    proposals = [r for r in results if r["method"]]
    at: dict[str, Any] = {}
    for t in THRESHOLDS:
        auto = [r for r in proposals if Decimal(r["confidence"]) >= Decimal(t)]
        right = sum(1 for r in auto if r["correct"])
        at[t] = {
            "auto_applied": len(auto),
            "correct": right,
            "precision": round(right / len(auto), 4) if auto else None,
            "precision_lower_95": round(lower_bound_95(right, len(auto)), 4),
            "recall": round(right / paying, 4),
        }
    return {
        "lines": len(results),
        "lines_paying_invoices": paying,
        "lines_paying_nothing": len(results) - paying,
        "proposals": len(proposals),
        "proposals_correct": sum(1 for r in proposals if r["correct"]),
        "wrong_proposals": [f"{r['file']}#{r['line_no']}" for r in proposals if not r["correct"]],
        "no_proposal": len(results) - len(proposals),
        "by_method": _count(r["method"] or "no_match" for r in results),
        "at_threshold": at,
        "results": results,
    }


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))


def summary(report: dict[str, Any]) -> dict[str, Any]:
    """The baseline: every number, without the per-line details."""
    return {k: v for k, v in report.items() if k != "results"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="save evals/baselines/cash.json")
    args = parser.parse_args()
    report = evaluate()
    for r in report["results"]:
        mark = "ok " if r["correct"] else "MISS"
        print(
            f"{mark} {r['file']:<28} #{r['line_no']:<2} {r['amount']:>12} "
            f"{(r['method'] or 'no_match'):<28} {r['confidence'] or '':<5} {r['reason']}"
        )
    print(json.dumps(summary(report), indent=2))
    if args.write:
        BASELINE.write_text(json.dumps(summary(report), indent=2) + "\n", encoding="utf-8")
        print(f"wrote {BASELINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
