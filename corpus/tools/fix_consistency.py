"""One-time consistency fixes found by validate.py in phase 0.5 (BUILD_LOG #005).

Every fix is idempotent: running this again changes nothing. What each one does and why:

1. Email timestamps ("2026-04-07T11:00:00+04:00") were missed by redate.py, because its ISO
   rule needed a word boundary after the day and "T" is a word character. They are shifted
   by the same 196 days now (guarded by CORPUS.json "timestamps_shifted").
2. The ten dunning eval cases had their own due dates, different from the invoices they
   name. Their hand-written rationales depend on those day counts, while the invoice dates
   are used nowhere else, so the INVOICES move: due = eval due date, issued = due - terms.
3. This week's bank lines pay invoices that the ERP data already showed as "paid" (some on
   dates after "today"). Then cash application would have nothing to do. Invoices named in
   this week's credit lines, or listed as open candidates in the cash eval cases, become
   OPEN (paid_date = null): the ERP hasn't heard about the payment yet. That's the product.
4. Aging labels and statuses are recomputed for every open invoice; invoices.csv is
   rewritten from invoices.json so the two files can't disagree.
5. agent-dun-008 (59 days) was labelled "60+ / legal-formal". The rubric forbids legal
   language below 60 days, so it becomes a boundary case: 31-60 / urgent / level 3.
   Date phrases in the dunning cases follow their due dates ("April 20" -> "November 2").
6. 23 training prompts said "Days overdue: 8-11" with bucket "0-7" and a friendly tone.
   Their emails were written for 0-7 and never mention the day count, so the prompt says 7.

Usage (from the repo root):
    uv run --no-project corpus/tools/fix_consistency.py
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from redate import Shift, shift_text
from validate import dunning_bucket, invoice_aging_label

CORPUS = Path(__file__).resolve().parents[1]
META = CORPUS / "CORPUS.json"
TIMESTAMP = re.compile(r"\b(20\d\d-\d\d-\d\d)(?=T\d\d:\d\d)")
INVOICE_REF = re.compile(r"INV-\d{4}-\d{4}")


def read(rel: str) -> str:
    with (CORPUS / rel).open(encoding="utf-8", newline="") as f:
        return f.read()


def write(rel: str, text: str) -> None:
    with (CORPUS / rel).open("w", encoding="utf-8", newline="") as f:
        f.write(text)


def dump_json(rel: str, data: Any) -> None:
    write(rel, json.dumps(data, indent=2, ensure_ascii=True) + "\n")  # the files' own style


# ---------------------------------------------------------------------------------- 1
def shift_missed_timestamps(meta: dict[str, Any]) -> None:
    if meta.get("timestamps_shifted"):
        return
    shift = Shift(days=196, old_today=date(2026, 4, 28))
    total = 0
    for path in sorted(CORPUS.rglob("*")):
        if path.suffix not in {".json", ".jsonl", ".csv", ".sql"} or "tools" in path.parts:
            continue
        if path == META:
            continue
        rel = str(path.relative_to(CORPUS))
        text = read(rel)
        new, n = TIMESTAMP.subn(lambda m: shift_text(m[1], shift), text)
        if n:
            write(rel, new)
            total += n
            print(f"  1. {rel}: {n} timestamps shifted")
    meta["timestamps_shifted"] = True
    write("CORPUS.json", json.dumps(meta, indent=2) + "\n")
    print(f"  1. {total} timestamps shifted in total")


# ---------------------------------------------------------------------------------- 2
def align_dunning_invoices(
    invoices: dict[str, dict[str, Any]], evals: list[dict[str, Any]]
) -> None:
    for s in evals:
        if s["agent_type"] != "dunning_drafter":
            continue
        inv = invoices[s["input"]["invoice_ref"]]
        due = date.fromisoformat(s["input"]["due_date"])
        if inv["due_date"] != due.isoformat():
            inv["due_date"] = due.isoformat()
            inv["issued_date"] = (due - timedelta(days=inv["payment_terms_days"])).isoformat()
            print(f"  2. {inv['invoice_number']}: due {due} (from {s['id']})")


# ---------------------------------------------------------------------------------- 3
def awaiting_cash_application(evals: list[dict[str, Any]]) -> set[str]:
    refs: set[str] = set()
    for path in sorted((CORPUS / "bank_statements").glob("*.mt940")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for entry, text in pairwise(lines):
            if entry.startswith(":61:") and re.match(r":61:\d{6}(?:\d{6}|\d{4})?R?C", entry):
                refs.update(INVOICE_REF.findall(text))
    for s in evals:
        if s["agent_type"] == "cash_applier":
            refs.update(o["invoice_number"] for o in s["input"].get("open_invoices") or [])
    return refs


def reopen(invoices: dict[str, dict[str, Any]], refs: set[str]) -> None:
    for ref in sorted(refs):
        inv = invoices[ref]
        if inv["status_label"] == "paid":
            inv["status_label"], inv["paid_date"] = "open", None
            print(f"  3. {ref}: paid -> open (its payment is in this week's bank lines)")


# ---------------------------------------------------------------------------------- 4
def recompute_aging(invoices: dict[str, dict[str, Any]], today: date) -> None:
    for inv in invoices.values():
        if inv["status_label"] == "paid":
            continue
        label = invoice_aging_label((today - date.fromisoformat(inv["due_date"])).days)
        inv["aging_status"] = label
        inv["status_label"] = "not_due" if label == "not_due" else "open"


def rewrite_csv(invoices: dict[str, dict[str, Any]]) -> None:
    text = read("odoo_seeds/invoices.csv")
    newline = "\r\n" if "\r\n" in text else "\n"
    rows = list(csv.DictReader(io.StringIO(text)))
    fields = list(rows[0].keys())
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, quoting=csv.QUOTE_ALL, lineterminator=newline)
    writer.writeheader()
    for row in rows:
        inv = invoices[row["invoice_number"]]
        for key in ("issued_date", "due_date", "status_label", "aging_status"):
            row[key] = inv[key]
        row["paid_date"] = inv["paid_date"] or ""
        writer.writerow(row)
    write("odoo_seeds/invoices.csv", out.getvalue())


# ---------------------------------------------------------------------------------- 5
def fix_dunning_labels(evals: list[dict[str, Any]]) -> None:
    for s in evals:
        if s["agent_type"] != "dunning_drafter":
            continue
        i, exp = s["input"], s["expected_decision"]
        due = date.fromisoformat(i["due_date"])
        phrases = exp["key_phrases_required"]
        for n, phrase in enumerate(phrases):
            if re.fullmatch(r"[A-Z][a-z]+ \d{1,2}", phrase):
                phrases[n] = f"{due:%B} {due.day}"
        if s["id"] == "agent-dun-008" and i["aging_bucket"] != dunning_bucket(i["days_overdue"]):
            i["aging_bucket"] = "31-60"
            s["description"] = (
                "Boundary: 59 days overdue is still 31-60 (urgent), not a final notice"
            )
            exp.update(
                {
                    "escalation_level": 3,
                    "tone": "urgent",
                    "key_phrases_required": ["INV-2026-0051", "AED 387,000", "59 days"],
                    "rationale": (
                        "59 days overdue is the last day of the 31-60 bucket. The rubric reserves "
                        "legal language and 'final notice' for 60+ days, so this must be urgent "
                        "but not legal: a hard 7-business-day deadline and the Finance "
                        "Controller as the contact. First time this customer is this late, so "
                        "acknowledge the relationship."
                    ),
                }
            )
            forbidden = exp["key_phrases_forbidden"]
            for word in ("legal action", "court", "final notice", "solicitor"):
                if word not in forbidden:
                    forbidden.append(word)
            print("  5. agent-dun-008: 60+/legal-formal -> 31-60/urgent (boundary case)")


# ---------------------------------------------------------------------------------- 6
def fix_dpo_days() -> None:
    rel = "dpo_data/preference_pairs.jsonl"
    out, fixed = [], 0
    for line in read(rel).splitlines(keepends=True):
        pair = json.loads(line)
        days = re.search(r"Days overdue: (-?\d+)", pair["prompt"])
        bucket = re.search(r"Aging bucket: (\S+)", pair["prompt"])
        if days and bucket and bucket[1] == "0-7" and int(days[1]) > 7:
            pair["prompt"] = pair["prompt"].replace(f"Days overdue: {days[1]}", "Days overdue: 7")
            fixed += 1
            line = json.dumps(pair, ensure_ascii=False) + ("\n" if line.endswith("\n") else "")
        out.append(line)
    if fixed:
        write(rel, "".join(out))
        print(f"  6. {fixed} training prompts: days overdue set to 7 to match bucket 0-7")


def main() -> None:
    meta = json.loads(read("CORPUS.json"))
    today = date.fromisoformat(meta["as_of_date"])
    shift_missed_timestamps(meta)

    invoice_list = json.loads(read("odoo_seeds/invoices.json"))
    invoices = {i["invoice_number"]: i for i in invoice_list}
    evals = json.loads(read("eval_data/agent_eval_scenarios.json"))

    align_dunning_invoices(invoices, evals)
    reopen(invoices, awaiting_cash_application(evals))
    recompute_aging(invoices, today)
    dump_json("odoo_seeds/invoices.json", invoice_list)
    rewrite_csv(invoices)

    fix_dunning_labels(evals)
    dump_json("eval_data/agent_eval_scenarios.json", evals)
    fix_dpo_days()
    print("done")


if __name__ == "__main__":
    main()
