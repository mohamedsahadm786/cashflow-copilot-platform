"""Check that every file in the demo corpus agrees with every other file.

master_data.json and invoices.json are the reference. Every other file (bank statements,
emails, disputes, eval sets, training pairs) must point at real invoices and customers,
use the same amounts, and have dates and labels that are correct for CORPUS.json's "today".

Each problem is printed with the file and record it was found in. Exit code 1 = errors.

Usage (from the repo root):
    uv run --no-project corpus/tools/validate.py
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

CORPUS = Path(__file__).resolve().parents[1]
INVOICE_REF = re.compile(r"INV-\d{4}-\d{4}")
NOISE_CATEGORIES = {"noise"}


# --------------------------------------------------------------- rules shared with the product
def invoice_aging_label(days_overdue: int) -> str:
    """The labels used in invoices.json (ERP-style aging)."""
    if days_overdue <= 0:
        return "not_due"
    if days_overdue <= 30:
        return "overdue_1_30"
    if days_overdue <= 60:
        return "overdue_31_60"
    return "overdue_60plus"


def dunning_bucket(days_overdue: int) -> str:
    """The reminder-tone buckets from corpus/dpo_data/dpo_rubric.md (BLUEPRINT §9)."""
    if days_overdue <= 7:
        return "0-7"
    if days_overdue <= 30:
        return "8-30"
    if days_overdue <= 60:
        return "31-60"
    return "60+"


TONE_FOR_BUCKET = {"0-7": "friendly", "8-30": "firm", "31-60": "urgent", "60+": "legal-formal"}


# --------------------------------------------------------------------------- report
@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: int = 0

    def check(self, ok: bool, where: str, message: str, *, warn: bool = False) -> None:
        self.checks += 1
        if not ok:
            (self.warnings if warn else self.errors).append(f"{where}: {message}")


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def load_json(rel: str) -> Any:
    return json.loads((CORPUS / rel).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- checks
def check_meta(r: Report, today: date, master: dict[str, Any]) -> None:
    r.check(master["as_of_date"] == today.isoformat(), "master_data.json", "as_of_date differs")
    env = (CORPUS.parent / ".env.example").read_text(encoding="utf-8")
    r.check(f"AS_OF_DATE={today.isoformat()}" in env, ".env.example", "AS_OF_DATE differs")


def check_invoices(
    r: Report, today: date, master: dict[str, Any], invoices: dict[str, dict[str, Any]]
) -> None:
    customers = {c["code"]: c for c in master["customers"]}
    with (CORPUS / "odoo_seeds/invoices.csv").open(encoding="utf-8", newline="") as f:
        csv_rows = {row["invoice_number"]: row for row in csv.DictReader(f)}
    r.check(set(csv_rows) == set(invoices), "invoices.csv", "different invoice numbers than JSON")

    for no, inv in invoices.items():
        where = f"invoices.json {no}"
        cust = customers.get(inv["customer_code"])
        r.check(cust is not None, where, f"unknown customer {inv['customer_code']}")
        if cust:
            r.check(inv["customer_name"] == cust["name"], where, "name differs from master")
            r.check(inv["payment_terms_days"] == cust["payment_terms_days"], where, "terms differ")
        issued, due = date.fromisoformat(inv["issued_date"]), date.fromisoformat(inv["due_date"])
        r.check(
            due == issued + timedelta(days=inv["payment_terms_days"]), where, "due ≠ issued + terms"
        )
        lines = sum(money(li["quantity"]) * money(li["unit_price_aed"]) for li in inv["line_items"])
        r.check(money(lines) == money(inv["amount_aed"]), where, f"lines sum {lines} ≠ amount")
        paid = inv["status_label"] == "paid"
        r.check(paid == bool(inv["paid_date"]), where, "paid_date doesn't match status")
        if paid:
            pd = date.fromisoformat(inv["paid_date"])
            r.check(issued <= pd <= today, where, f"paid_date {pd} outside issued..today")
        else:
            label = invoice_aging_label((today - due).days)
            r.check(inv["aging_status"] == label, where, f"aging {inv['aging_status']} ≠ {label}")
            expected_status = "not_due" if label == "not_due" else "open"
            r.check(inv["status_label"] == expected_status, where, "status doesn't match aging")
        row = csv_rows.get(no)
        if row:
            for key in ("customer_code", "issued_date", "due_date", "status_label", "aging_status"):
                r.check(row[key] == str(inv[key]), f"invoices.csv {no}", f"{key} differs from JSON")
            r.check(
                money(row["amount_aed"]) == money(inv["amount_aed"]),
                f"invoices.csv {no}",
                "amount differs from JSON",
            )


@dataclass
class BankLine:
    file: str
    date: date
    amount: Decimal
    credit: bool
    text: str


def read_mt940(path: Path) -> Iterator[BankLine | tuple[str, Decimal, Decimal, Decimal]]:
    """Yield bank lines, then one ('balance', opening, movements, closing) tuple."""
    text = path.read_text(encoding="utf-8")
    opening = closing = movements = Decimal(0)
    pending: tuple[date, Decimal, bool] | None = None
    for line in text.splitlines():
        if line.startswith(":60F:") or line.startswith(":62F:"):
            sign = 1 if line[5] == "C" else -1
            value = sign * Decimal(line[15:].replace(",", "."))
            if line.startswith(":60F:"):
                opening = value
            else:
                closing = value
        elif line.startswith(":61:"):
            m = re.match(r":61:(\d{6})(?:\d{6}|\d{4})?(R?[CD])([\d,]+)", line)
            if not m:
                raise SystemExit(f"{path.name}: unreadable :61: line {line!r}")
            d = date(2000 + int(m[1][:2]), int(m[1][2:4]), int(m[1][4:]))
            amt = Decimal(m[3].replace(",", "."))
            credit = m[2].endswith("C")
            movements += amt if credit else -amt
            pending = (d, amt, credit)
        elif line.startswith(":86:") and pending:
            yield BankLine(path.name, pending[0], pending[1], pending[2], line[4:].strip())
            pending = None
    yield ("balance", opening, movements, closing)


def check_bank(r: Report, today: date, invoices: dict[str, dict[str, Any]]) -> list[BankLine]:
    lines: list[BankLine] = []
    for path in sorted((CORPUS / "bank_statements").glob("*.mt940")):
        file_day = date.fromisoformat(path.stem.removeprefix("statement_"))
        r.check(file_day <= today, path.name, "statement is in the future")
        for item in read_mt940(path):
            if isinstance(item, tuple):
                _, opening, movements, closing = item
                r.check(opening + movements == closing, path.name, "opening + lines ≠ closing")
                continue
            lines.append(item)
            r.check(item.date == file_day, path.name, f"line dated {item.date}, file {file_day}")
            for ref in INVOICE_REF.findall(item.text):
                r.check(ref in invoices, path.name, f"unknown invoice {ref} in {item.text!r}")
                if item.credit and ref in invoices:
                    # The payment is arriving this week, so the ERP can't have it as paid yet:
                    # matching it is the product's job.
                    r.check(
                        invoices[ref]["status_label"] != "paid",
                        path.name,
                        f"{ref} is paid in the ERP but its payment is in this statement",
                    )
        r.check(
            file_day.weekday() < 5,
            path.name,
            f"statement on a {file_day:%A} (UAE weekend)",
            warn=True,
        )
    return lines


def check_emails(
    r: Report, today: date, master: dict[str, Any], invoices: dict[str, dict[str, Any]]
) -> None:
    contacts = {c["email"] for c in master["contacts"]}
    customers = {c["code"] for c in master["customers"]}
    mailbox = master["tenant"]["ar_mailbox"]
    for e in load_json("emails/emails.json"):
        where = f"emails.json #{e['id']}"
        r.check(e["to"] == mailbox, where, f"sent to {e['to']}, not the AR mailbox")
        sent = date.fromisoformat(e["date"][:10])
        recent = today - timedelta(days=400) <= sent <= today
        r.check(recent, where, f"email date {sent} not recent")
        for ref in e["references_invoices"] or []:
            r.check(ref in invoices, where, f"unknown invoice {ref}")
            inv = invoices.get(ref)
            if inv and e["customer_code"]:
                r.check(inv["customer_code"] == e["customer_code"], where, f"{ref} is not theirs")
        if e["category"] in NOISE_CATEGORIES:
            continue
        r.check(e["customer_code"] in customers, where, f"unknown customer {e['customer_code']}")
        auto = e["from"].split("@")[0] in {"outofoffice", "noreply"}
        r.check(auto or e["from"].lower() in contacts, where, f"sender {e['from']} not a contact")


def check_disputes(r: Report, today: date, invoices: dict[str, dict[str, Any]]) -> None:
    disputes = load_json("disputes/disputes.json")
    sql = (CORPUS / "disputes/disputes.sql").read_text(encoding="utf-8")
    for d in disputes:
        where = f"disputes.json {d['id']}"
        r.check(f"'{d['id']}'" in sql, where, "missing from disputes.sql")
        inv = invoices.get(d["invoice_ref"])
        r.check(inv is not None, where, f"unknown invoice {d['invoice_ref']}")
        if inv:
            r.check(inv["customer_code"] == d["customer_code"], where, "invoice customer differs")
            r.check(money(inv["amount_aed"]) == money(d["amount_aed"]), where, "amount differs")
        disputed = money(d["amount_disputed_aed"])
        r.check(disputed <= money(d["amount_aed"]), where, "disputed > amount")
        if d.get("resolution_amount_aed") is not None:
            r.check(
                money(d["resolution_amount_aed"]) <= money(d["amount_disputed_aed"]),
                where,
                "resolution > disputed",
            )
        detected = date.fromisoformat(d["detected_at"])
        r.check(detected <= today, where, "detected in the future")
        if d.get("resolved_at"):
            r.check(detected <= date.fromisoformat(d["resolved_at"]) <= today, where, "resolved_at")
    r.check(sql.count("INSERT") >= 1, "disputes.sql", "no INSERT statements")


def check_evals(
    r: Report, today: date, invoices: dict[str, dict[str, Any]], dispute_ids: set[str]
) -> None:
    for s in load_json("eval_data/agent_eval_scenarios.json"):
        where = f"agent_eval_scenarios {s['id']}"
        i, exp = s["input"], s["expected_decision"]
        if s["agent_type"] == "dunning_drafter":
            inv = invoices.get(i["invoice_ref"])
            r.check(inv is not None, where, f"unknown invoice {i['invoice_ref']}")
            due = date.fromisoformat(i["due_date"])
            days = (today - due).days
            r.check(i["days_overdue"] == days, where, f"days_overdue {i['days_overdue']} ≠ {days}")
            bucket = dunning_bucket(i["days_overdue"])
            r.check(i["aging_bucket"] == bucket, where, f"bucket {i['aging_bucket']} ≠ {bucket}")
            tone_ok = exp["tone"] == TONE_FOR_BUCKET[bucket]
            r.check(tone_ok, where, f"tone {exp['tone']} for {bucket}")
            if inv:
                r.check(inv["due_date"] == i["due_date"], where, "due_date differs from invoice")
                r.check(money(inv["amount_aed"]) == money(i["amount_aed"]), where, "amount differs")
            for phrase in exp["key_phrases_required"]:
                if re.fullmatch(r"[A-Z][a-z]+ \d{1,2}", phrase):
                    want = f"{due:%B} {due.day}"
                    r.check(phrase == want, where, f"date phrase {phrase!r} ≠ due date {want!r}")
        elif s["agent_type"] == "dispute_detector":
            if i["invoice_ref"] is None:  # e.g. "send us a statement of account"
                r.check(not exp["is_dispute"], where, "a dispute needs an invoice")
                continue
            inv = invoices.get(i["invoice_ref"])
            r.check(inv is not None, where, f"unknown invoice {i['invoice_ref']}")
            if inv:
                r.check(
                    money(inv["amount_aed"]) == money(i["invoice_amount_aed"]),
                    where,
                    "invoice amount differs",
                )
            for d in i.get("past_disputes") or []:
                ref = d if isinstance(d, str) else d.get("id")
                r.check(ref in dispute_ids, where, f"unknown past dispute {ref}")
        elif s["agent_type"] == "cash_applier":
            for oi in i.get("open_invoices") or []:
                inv = invoices.get(oi["invoice_number"])
                r.check(inv is not None, where, f"unknown invoice {oi['invoice_number']}")
                if inv:
                    r.check(
                        money(inv["amount_aed"]) == money(oi["amount_aed"]),
                        where,
                        f"{oi['invoice_number']} amount differs",
                    )
                    r.check(inv["status_label"] != "paid", where, f"{oi['invoice_number']} is paid")
            matched = exp.get("matched_invoices") or []
            for ref in matched:
                r.check(ref in invoices, where, f"unknown matched invoice {ref}")
            applied = sum(money(a) for a in exp.get("applied_amounts") or [])
            r.check(applied <= money(i["amount_aed"]), where, "applied more than the bank line")

    for q in load_json("eval_data/rag_eval_set.json"):
        for chunk in q.get("expected_chunks") or []:
            if re.fullmatch(r"D-\d{3}", chunk):
                r.check(chunk in dispute_ids, f"rag_eval_set {q['id']}", f"unknown dispute {chunk}")


def check_dpo(r: Report) -> None:
    path = CORPUS / "dpo_data/preference_pairs.jsonl"
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, start=1):
            prompt = json.loads(line)["prompt"]
            days = re.search(r"Days overdue: (-?\d+)", prompt)
            bucket = re.search(r"Aging bucket: (\S+)", prompt)
            if days and bucket:
                want = dunning_bucket(int(days[1]))
                r.check(bucket[1] == want, f"preference_pairs.jsonl line {n}", f"bucket ≠ {want}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows consoles
    r = Report()
    today = date.fromisoformat(load_json("CORPUS.json")["as_of_date"])
    master = load_json("master_data.json")
    invoices = {i["invoice_number"]: i for i in load_json("odoo_seeds/invoices.json")}
    dispute_ids = {d["id"] for d in load_json("disputes/disputes.json")}

    check_meta(r, today, master)
    check_invoices(r, today, master, invoices)
    check_bank(r, today, invoices)
    check_emails(r, today, master, invoices)
    check_disputes(r, today, invoices)
    check_evals(r, today, invoices, dispute_ids)
    check_dpo(r)

    for w in r.warnings:
        print(f"WARN  {w}")
    for e in r.errors:
        print(f"ERROR {e}")
    print(f"{r.checks} checks: {len(r.errors)} errors, {len(r.warnings)} warnings (today={today})")
    sys.exit(1 if r.errors else 0)


if __name__ == "__main__":
    main()
