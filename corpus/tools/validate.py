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
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

CORPUS = Path(__file__).resolve().parents[1]
INVOICE_REF = re.compile(r"INV-\d{4}-\d{4}")
# Mail that may come from outside the allowlist: newsletters, auto-replies, vendors (noise)
# and fraud (phishing, added in 3.2). Everything else is a customer's and must come from a
# contact in master_data.json.
OUTSIDE_SENDER_CATEGORIES = {"noise", "phishing"}
# Every label the email files may use (the classifier's mapping, backend
# `cashflow.mail.classify.CORPUS_LABELS`, must cover each one).
EMAIL_CATEGORIES = {
    "dispute_damaged_goods",
    "dispute_pricing_error",
    "dispute_delivery_delay",
    "dispute_quantity_mismatch",
    "payment_confirmation",
    "remittance_advice",
    "promise_to_pay",
    "general_query",
    "noise",
    "prompt_injection",
    "phishing",
}
EMAIL_FILES = ("emails.json", "emails_ar.json", "emails_extra.json")
PAYMENT_CATEGORIES = {"payment_confirmation", "remittance_advice"}
ARABIC = re.compile("[\u0600-\u06ff]")
PARTIAL_AR = "\u062c\u0632\u0626\u064a\u0629"  # "partial" in Arabic
NS = {
    "camt": "urn:iso:std:iso:20022:tech:xsd:camt.053.001.08",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
}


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
    all_mail = [(name, e) for name in EMAIL_FILES for e in load_json(f"emails/{name}")]
    ids = [e["id"] for _, e in all_mail]
    r.check(len(ids) == len(set(ids)), "emails", "duplicate email ids across files")
    counts = load_json("CORPUS.json").get("emails", {})
    for name in EMAIL_FILES:
        n = sum(1 for file, _ in all_mail if file == name)
        r.check(counts.get(name) == n, "CORPUS.json", f"emails.{name} is not {n}")
    r.check(counts.get("total") == len(all_mail), "CORPUS.json", "emails.total is wrong")
    for file, e in all_mail:
        where = f"{file} #{e['id']}"
        r.check(e["category"] in EMAIL_CATEGORIES, where, f"unknown category {e['category']}")
        if file == "emails_ar.json":
            r.check(e.get("language") in {"ar", "mixed"}, where, "language must be ar or mixed")
            r.check(bool(ARABIC.search(e["body"])), where, "no Arabic text")
        if file == "emails_extra.json":
            lang = e.get("language")
            r.check(lang in {"en", "ar", "mixed"}, where, "language must be en, ar or mixed")
            has_arabic = bool(ARABIC.search(e["subject"] + e["body"]))
            r.check(has_arabic == (lang != "en"), where, f"language {lang} vs the text's script")
        r.check(e["to"] == mailbox, where, f"sent to {e['to']}, not the AR mailbox")
        sent = date.fromisoformat(e["date"][:10])
        recent = today - timedelta(days=400) <= sent <= today
        r.check(recent, where, f"email date {sent} not recent")
        for ref in e["references_invoices"] or []:
            r.check(ref in invoices, where, f"unknown invoice {ref}")
            inv = invoices.get(ref)
            if inv and e["customer_code"]:
                r.check(inv["customer_code"] == e["customer_code"], where, f"{ref} is not theirs")
        if e["category"] in OUTSIDE_SENDER_CATEGORIES:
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


@dataclass
class Credit:
    file: str
    day: date
    amount: Decimal
    text: str


def check_dispute_scenarios(
    r: Report, today: date, master: dict[str, Any], invoices: dict[str, dict[str, Any]]
) -> None:
    """eval_data/dispute_scenarios.json (3.6, generate_dispute_scenarios.py): every case
    is built from real records, and its dates and amounts add up."""
    path = CORPUS / "eval_data/dispute_scenarios.json"
    if not path.exists():
        return
    contacts = {(c["customer_code"], c["email"]) for c in master["contacts"]}
    for s in load_json("eval_data/dispute_scenarios.json"):
        where = f"dispute_scenarios {s['id']}"
        inv = invoices.get(s["invoice_ref"])
        r.check(inv is not None, where, f"unknown invoice {s['invoice_ref']}")
        if inv is None:
            continue
        r.check(inv["customer_code"] == s["customer_code"], where, "invoice of another customer")
        r.check(inv["status_label"] != "paid", where, "the invoice is paid")
        r.check(money(s["claimed_amount_aed"]) <= money(inv["amount_aed"]), where, "claim > total")
        prices = {money(li["unit_price_aed"]) for li in inv["line_items"]}
        r.check(money(s["unit_price_aed"]) in prices, where, "unit price not on the invoice")
        notified = date.fromisoformat(s["notified_on"])
        r.check(notified <= today, where, "notified after today")
        r.check(s["received_at"][:10] == s["notified_on"], where, "received_at is not the notice")
        if s["delivered_on"] is not None:
            delivered = date.fromisoformat(s["delivered_on"])
            issued = date.fromisoformat(inv["issued_date"])
            r.check(delivered == issued, where, "delivery ≠ invoice date")
            days = sum(
                (delivered + timedelta(days=n)).weekday() not in (4, 5)
                for n in range(1, (notified - delivered).days + 1)
            )
            r.check(days == s["business_days_delivery_to_notice"], where, f"{days} business days")
        r.check((s["customer_code"], s["email"]["from"]) in contacts, where, "sender not a contact")
        r.check(s["invoice_ref"] in s["email"]["body"], where, "the email doesn't name the invoice")
        for g in s["group_open_disputes"]:
            other = invoices.get(g["invoice_ref"])
            r.check(
                other is not None and other["customer_code"] == g["customer_code"],
                where,
                f"group dispute invoice {g['invoice_ref']}",
            )


def check_other_bank_files(
    r: Report, today: date, master: dict[str, Any], invoices: dict[str, dict[str, Any]]
) -> list[Credit]:
    """camt.053 XML and CSV exports: account, balances, dates, invoice refs."""
    accounts = {a["iban"] for a in master["tenant"]["bank_accounts"]}
    credits: list[Credit] = []

    def credit_ref_checks(file: str, text: str) -> None:
        for ref in INVOICE_REF.findall(text):
            r.check(ref in invoices, file, f"unknown invoice {ref}")
            if ref in invoices:
                r.check(invoices[ref]["status_label"] != "paid", file, f"{ref} already paid")

    for path in sorted((CORPUS / "bank_statements").glob("camt053_*.xml")):
        day = date.fromisoformat(path.stem.removeprefix("camt053_"))
        root = ET.parse(path).getroot()  # noqa: S314  (our own corpus files)
        stmt = root.find("camt:BkToCstmrStmt/camt:Stmt", NS)
        r.check(stmt is not None, path.name, "no Stmt element")
        if stmt is None:
            continue
        acct = stmt.findtext("camt:Acct/camt:Id/camt:IBAN", "", NS)
        r.check(acct in accounts, path.name, f"account {acct} not in master_data")
        bal: dict[str, Decimal] = {}
        for b in stmt.findall("camt:Bal", NS):
            sign = 1 if b.findtext("camt:CdtDbtInd", "", NS) == "CRDT" else -1
            code = b.findtext("camt:Tp/camt:CdOrPrtry/camt:Cd", "", NS)
            bal[code] = sign * Decimal(b.findtext("camt:Amt", "0", NS))
        movement = Decimal(0)
        for n in stmt.findall("camt:Ntry", NS):
            amt = Decimal(n.findtext("camt:Amt", "0", NS))
            is_credit = n.findtext("camt:CdtDbtInd", "", NS) == "CRDT"
            movement += amt if is_credit else -amt
            booked = date.fromisoformat(n.findtext("camt:BookgDt/camt:Dt", "", NS))
            r.check(booked == day, path.name, f"entry booked {booked}, file {day}")
            text = n.findtext("camt:NtryDtls/camt:TxDtls/camt:RmtInf/camt:Ustrd", "", NS)
            if is_credit:
                credit_ref_checks(path.name, text)
                credits.append(Credit(path.name, day, amt, text))
        r.check(bal["OPBD"] + movement == bal["CLBD"], path.name, "OPBD + entries != CLBD")
        r.check(day <= today, path.name, "statement in the future")

    for path in sorted((CORPUS / "bank_statements").glob("bank_export_*.csv")):
        day = date.fromisoformat(path.stem.removeprefix("bank_export_"))
        rows = list(csv.reader(path.read_text(encoding="utf-8").splitlines()))
        header = {row[0]: row[1] for row in rows[:4]}
        r.check(header.get("Account Number") in accounts, path.name, "account not in master")
        table = rows[rows.index([]) + 2 :]  # after the blank line and the column titles
        balance = _num(table[0][6])
        for tx_date, _value, text, _ref, debit, credit, running in table[1:]:
            balance += _num(credit) - _num(debit)
            r.check(balance == _num(running), path.name, f"running balance wrong at {text!r}")
            r.check(tx_date == day.strftime("%d/%m/%Y"), path.name, f"row dated {tx_date}")
            if credit:
                credit_ref_checks(path.name, text)
                credits.append(Credit(path.name, day, _num(credit), text))
    return credits


def _num(text: str) -> Decimal:
    return Decimal(text.replace(",", "")) if text else Decimal(0)


def check_payment_stories(
    r: Report, invoices: dict[str, dict[str, Any]], credits: list[Credit]
) -> None:
    """Every Arabic payment email must have its money in one of the bank files."""
    amounts = {c.amount for c in credits}
    for e in load_json("emails/emails_ar.json"):
        if e["category"] not in PAYMENT_CATEGORIES:
            continue
        each = [money(invoices[ref]["amount_aed"]) for ref in e["references_invoices"]]
        partial = PARTIAL_AR in e["body"]  # a partial payment: the bank shows less
        found = sum(each) in amounts or any(x in amounts for x in each) or partial
        r.check(found, f"emails_ar.json #{e['id']}", "no bank credit matches this payment")


def check_einvoices(r: Report, master: dict[str, Any], invoices: dict[str, dict[str, Any]]) -> None:
    trn = {c["code"]: c["trn"] for c in master["customers"]}
    for path in sorted((CORPUS / "einvoices/invoices").glob("*.xml")):
        where = f"einvoices/{path.name}"
        doc = ET.parse(path).getroot()  # noqa: S314  (our own corpus files)
        number = doc.findtext("cbc:ID", "", NS)
        inv = invoices.get(number)
        r.check(inv is not None, where, f"unknown invoice {number}")
        mls_path = CORPUS / "einvoices/mls" / f"MLS-{number}.xml"
        r.check(mls_path.exists(), where, "no MLS for this e-invoice")
        if inv is None or not mls_path.exists():
            continue
        mls = ET.parse(mls_path).getroot()  # noqa: S314  (our own corpus files)
        resp = "cac:DocumentResponse/cac:Response/"
        code = mls.findtext(resp + "cbc:ResponseCode", "", NS)
        reason = mls.findtext(resp + "cac:Status/cbc:StatusReasonCode", "", NS)
        ref = mls.findtext("cac:DocumentResponse/cac:DocumentReference/cbc:ID", "", NS)
        r.check(code in {"AB", "AP", "RE"}, where, f"MLS code {code!r}")
        r.check(ref == number, where, "MLS points at another document")
        r.check((code == "RE") == bool(reason), where, "RE needs a reason code (and only RE)")
        r.check(
            doc.findtext("cbc:CustomizationID", "", NS) == "urn:peppol:pint:billing-1@ae-1",
            where,
            "not a PINT AE document",
        )
        r.check(doc.findtext("cbc:IssueDate", "", NS) == inv["issued_date"], where, "IssueDate")
        due = doc.findtext("cbc:DueDate", None, NS)
        if due is None:
            r.check(code == "RE" and reason == "SV", where, "DueDate missing but not rejected")
        else:
            r.check(due == inv["due_date"], where, "DueDate differs from the ERP")
        totals = "cac:LegalMonetaryTotal/cbc:"
        payable = Decimal(doc.findtext(totals + "PayableAmount", "0", NS))
        net = Decimal(doc.findtext(totals + "TaxExclusiveAmount", "0", NS))
        vat = Decimal(doc.findtext("cac:TaxTotal/cbc:TaxAmount", "0", NS))
        r.check(payable == money(inv["amount_aed"]), where, "PayableAmount != ERP amount")
        r.check(net + vat == payable, where, "net + VAT != payable")
        r.check(abs(net * Decimal("0.05") - vat) <= Decimal("0.01"), where, "VAT is not 5%")
        lines = sum(
            (
                Decimal(x.text or "0")
                for x in doc.findall("cac:InvoiceLine/cbc:LineExtensionAmount", NS)
            ),
            Decimal(0),
        )
        r.check(lines == net, where, "line totals != net amount")
        buyer = doc.findtext(
            "cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID", "", NS
        )
        wrong_trn = buyer != trn[inv["customer_code"]]
        r.check(wrong_trn == (code == "RE" and reason == "BV"), where, "TRN vs MLS mismatch")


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


# --------------------------------------------------------------------------- the CRM (4.0)
SF_OPEN_STAGES = {
    "Prospecting",
    "Qualification",
    "Needs Analysis",
    "Value Proposition",
    "Id. Decision Makers",
    "Perception Analysis",
    "Proposal/Price Quote",
    "Negotiation/Review",
}
SF_CLOSED_STAGES = {"Closed Won", "Closed Lost"}
# The tenant defaults of the sales-hold rule (backend `cashflow.crm.holds`, approved
# 29 Nov 2026): an open AED deal >= 100,000.00 closing within 90 days of today.
HOLD_MIN_AMOUNT = Decimal("100000.00")
HOLD_WINDOW_DAYS = 90
# What each case must come out as under the rule.
CRM_CASES = {
    "hold": "hold",
    "far": "none",
    "small": "none",
    "won": "none",
    "not_aed": "currency_task",
    "unlinked": "ignored",
    "none": "none",
}
SPECIAL_CASES = ("hold", "far", "small", "won", "not_aed", "unlinked")


def crm_outcome(opp: dict[str, Any], linked: bool, today: date) -> str:
    """The backend rule, restated: ignored (no linked customer) | hold | currency_task | none."""
    if not linked:
        return "ignored"
    close = date.fromisoformat(opp["close_date"])
    in_window = today <= close <= today + timedelta(days=HOLD_WINDOW_DAYS)
    if opp["stage"] in SF_CLOSED_STAGES or not in_window:
        return "none"
    if opp["currency"] != "AED":
        return "currency_task"
    return "hold" if money(opp["amount"]) >= HOLD_MIN_AMOUNT else "none"


def check_crm(r: Report, today: date, master: dict[str, Any]) -> None:
    """corpus/crm/salesforce_seed.json against master_data.json (generate_crm.py)."""
    where = "crm/salesforce_seed.json"
    seed = load_json(where)
    field_name = seed["external_id_field"]
    r.check(seed["as_of_date"] == today.isoformat(), where, "as_of_date differs from CORPUS.json")
    r.check(field_name == "Cashflow_Customer_Code__c", where, "unexpected external_id_field")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from generate_crm import build  # the generator is the spec: the file must be its output

    r.check(seed == build(master), where, "differs from generate_crm.py's output: regenerate it")

    codes = {c["code"] for c in master["customers"]}
    accounts = {a["key"]: a for a in seed["accounts"]}
    r.check(len(accounts) == len(seed["accounts"]), where, "account keys repeat")
    linked = [a[field_name] for a in seed["accounts"] if a[field_name] is not None]
    r.check(sorted(linked) == sorted(codes), where, "not exactly one account per customer code")
    r.check(len(linked) < len(accounts), where, "no unlinked account (the ignore case)")
    for a in seed["accounts"]:
        r.check(
            a["owner"]["email"].endswith("@rimalcrest-distribution.example.com"),
            f"{where} account {a['key']}",
            "the owner must be one of the seller's people",
        )

    erp_people = {(p["customer_code"], p["email"].lower()) for p in master["contacts"]}
    erp_addresses = {e for _, e in erp_people}
    seen: set[tuple[str, str]] = set()
    emails: list[str] = []
    crm_only: set[str] = set()
    for c in seed["contacts"]:
        at = f"{where} contact {c['key']}"
        r.check(c["account"] in accounts, at, "unknown account")
        r.check(c["email"] == c["email"].lower() and "@" in c["email"], at, "email not lower-case")
        emails.append(c["email"])
        if c["in_erp"]:
            r.check((c["account"], c["email"]) in erp_people, at, "in_erp but not in master_data")
            seen.add((c["account"], c["email"]))
        else:
            # The allowlist test depends on it: a CRM-only address is nobody's ERP contact.
            r.check(c["email"] not in erp_addresses, at, "a CRM-only contact is in master_data")
            crm_only.add(c["account"])
    r.check(len(emails) == len(set(emails)), where, "contact emails repeat")
    r.check(seen == erp_people, where, "not every master_data contact is in the CRM")
    r.check(codes <= crm_only, where, "a customer without a CRM-only contact")

    outcomes: dict[str, int] = {}
    keys = [o["key"] for o in seed["opportunities"]]
    r.check(len(keys) == len(set(keys)), where, "opportunity keys repeat")
    for o in seed["opportunities"]:
        at = f"{where} opportunity {o['key']}"
        account = accounts.get(o["account"])
        r.check(account is not None, at, "unknown account")
        r.check(o["stage"] in SF_OPEN_STAGES | SF_CLOSED_STAGES, at, "not a standard stage")
        r.check(re.fullmatch(r"[A-Z]{3}", o["currency"]) is not None, at, "bad currency")
        r.check(
            re.fullmatch(r"\d+\.\d{2}", o["amount"]) is not None and money(o["amount"]) > 0,
            at,
            "amount must be > 0 with 2 decimals",
        )
        r.check(o["case"] in CRM_CASES, at, f"unknown case {o['case']!r}")
        if account is None or o["case"] not in CRM_CASES:
            continue
        got = crm_outcome(o, account[field_name] in codes, today)
        outcomes[got] = outcomes.get(got, 0) + 1
        r.check(got == CRM_CASES[o["case"]], at, f"the rule gives {got}, the case says {o['case']}")
    cases = [o["case"] for o in seed["opportunities"]]
    for case in SPECIAL_CASES:
        r.check(cases.count(case) == 1, where, f"needs exactly one {case!r} opportunity")
    r.check(outcomes.get("hold") == 1, where, "the demo has exactly one sales hold")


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
    credits = check_other_bank_files(r, today, master, invoices)
    check_payment_stories(r, invoices, credits)
    check_einvoices(r, master, invoices)
    check_disputes(r, today, invoices)
    check_evals(r, today, invoices, dispute_ids)
    check_dispute_scenarios(r, today, master, invoices)
    check_dpo(r)
    check_crm(r, today, master)

    for w in r.warnings:
        print(f"WARN  {w}")
    for e in r.errors:
        print(f"ERROR {e}")
    print(f"{r.checks} checks: {len(r.errors)} errors, {len(r.warnings)} warnings (today={today})")
    sys.exit(1 if r.errors else 0)


if __name__ == "__main__":
    main()
