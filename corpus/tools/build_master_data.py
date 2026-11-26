"""Build corpus/master_data.json: the single source of truth for the demo tenant's customers.

It combines what the other corpus files already say about each customer:
  - odoo_seeds/invoices.json           -> customer code, ERP id, legal name, payment terms
  - salesforce_imports/*.csv           -> industry, size, address, website, contacts
  - emails/emails.json                 -> contacts who wrote in but aren't in the CRM
  - bank_statements/*.mt940            -> the tenant's own bank account

Other corpus files must agree with this one; phase 0.5's validator checks that.

Deliberate choices:
  - TRNs (UAE tax numbers) are synthetic and obviously sequential (100000000000001…).
  - `aliases` holds only short forms an AR team would know (legal suffix dropped).
    Bank-text abbreviations such as "DFM" or "ADHG" are NOT listed: finding those is the
    matching engine's job, and listing them here would make the evals too easy.

Usage (from the repo root):
    uv run corpus/tools/build_master_data.py
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

CORPUS = Path(__file__).resolve().parents[1]
OUT = CORPUS / "master_data.json"

LEGAL_SUFFIXES = re.compile(r"\s+(?:LLC|L\.L\.C\.?|Co\.?|FZE|FZCO|Group|Holdings)$", re.IGNORECASE)
NOT_CUSTOMERS = ("zoom.", "businessdayme.", "officepro-supplies.", "globalsupplies-generic.")
# Automated senders are never contacts: contacts are the outbound e-mail allowlist.
AUTOMATED = ("outofoffice", "noreply", "no-reply", "mailer-daemon", "newsletters", "marketing")


def contact_role(title: str) -> str:
    """Map a job title to the blueprint's contact roles (billing / ap / owner / other)."""
    t = title.lower()
    if any(w in t for w in ("ap clerk", "accounts", "payable", "finance", "cfo", "treasur")):
        return "ap"
    return "other"


def short_name(name: str) -> str:
    return LEGAL_SUFFIXES.sub("", name).strip()


def load_customers() -> dict[str, dict[str, Any]]:
    invoices = json.loads((CORPUS / "odoo_seeds/invoices.json").read_text(encoding="utf-8"))
    customers: dict[str, dict[str, Any]] = {}
    for inv in invoices:
        c = customers.setdefault(
            inv["customer_code"],
            {
                "code": inv["customer_code"],
                "erp_id": inv["customer_id"],
                "name": inv["customer_name"],
                "payment_terms_days": inv["payment_terms_days"],
            },
        )
        if c["payment_terms_days"] != inv["payment_terms_days"]:
            raise SystemExit(f"{c['code']}: invoices disagree on payment terms")
    return customers


def add_crm(customers: dict[str, dict[str, Any]]) -> None:
    by_name = {c["name"]: c for c in customers.values()}
    path = CORPUS / "salesforce_imports/salesforce_accounts.csv"
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            c = by_name.get(row["Name"])
            if c is None:
                raise SystemExit(f"CRM account {row['Name']!r} has no invoices")
            c.update(
                {
                    "industry": row["Industry"],
                    "annual_revenue_aed": int(row["AnnualRevenue"]),
                    "employees": int(row["NumberOfEmployees"]),
                    "address": f"{row['BillingStreet']}, {row['BillingCity']}",
                    "city": row["BillingCity"],
                    "phone": row["Phone"],
                    "website": row["Website"],
                    "relationship_notes": row["Description"],
                }
            )


# 3.6: the CRM's own words for a group ("group parent of TechMart Electronics LLC and Dubai
# Fashion Mart"): the only place the corpus states who owns whom.
GROUP_PARENT = re.compile(r"group parent of (.+?)\.(?:\s|$)")


def add_groups(customers: dict[str, dict[str, Any]]) -> None:
    """Set each subsidiary's `parent_code` from its parent's CRM description."""
    by_name = {c["name"]: c for c in customers.values()}
    for parent in customers.values():
        m = GROUP_PARENT.search(parent.get("relationship_notes", ""))
        if m is None:
            continue
        for name in re.split(r",\s*|\s+and\s+", m.group(1)):
            child = by_name.get(name.strip())
            if child is None:
                raise SystemExit(f"{parent['name']}: group member {name!r} is not a customer")
            child["parent_code"] = parent["code"]


def load_contacts(customers: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    code_by_name = {c["name"]: c["code"] for c in customers.values()}
    contacts: dict[str, dict[str, Any]] = {}
    path = CORPUS / "salesforce_imports/salesforce_contacts.csv"
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            email = row["Email"].lower()
            contacts[email] = {
                "customer_code": code_by_name[row["AccountName"]],
                "name": f"{row['FirstName']} {row['LastName']}",
                "email": email,
                "phone": row["Phone"],
                "title": row["Title"],
                "role": contact_role(row["Title"]),
                "preferred_language": "en",
                "source": "crm",
            }

    # People who emailed the AR inbox but aren't in the CRM (matched to a customer by domain).
    domain_owner = {c["email"].split("@")[1]: c["customer_code"] for c in contacts.values()}
    emails = json.loads((CORPUS / "emails/emails.json").read_text(encoding="utf-8"))
    for e in emails:
        sender = e["from"].lower()
        domain = sender.split("@")[1]
        local = sender.split("@")[0]
        if (
            sender in contacts
            or local in AUTOMATED
            or domain.startswith(NOT_CUSTOMERS)
            or domain not in domain_owner
        ):
            continue
        contacts[sender] = {
            "customer_code": domain_owner[domain],
            "name": " ".join(part.capitalize() for part in local.split(".")),
            "email": sender,
            "phone": None,
            "title": None,
            "role": "other",
            "preferred_language": "en",
            "source": "email",
        }
    return sorted(contacts.values(), key=lambda c: (c["customer_code"], c["email"]))


def tenant_iban() -> str:
    ibans = set()
    for path in (CORPUS / "bank_statements").glob("*.mt940"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(":25:"):
                ibans.add(line[4:].split("/")[0])
    if len(ibans) != 1:
        raise SystemExit(f"expected one tenant bank account, found {sorted(ibans)}")
    return ibans.pop()


def bank_accounts() -> list[dict[str, str]]:
    """Every tenant account that appears in a statement, with the format its bank sends."""
    accounts = {tenant_iban(): "mt940"}
    for path in (CORPUS / "bank_statements").glob("camt053_*.xml"):
        found = re.search(r"<IBAN>([A-Z0-9]+)</IBAN>", path.read_text(encoding="utf-8"))
        if found:
            accounts.setdefault(found[1], "camt.053")
    for path in (CORPUS / "bank_statements").glob("bank_export_*.csv"):
        for row in csv.reader(path.read_text(encoding="utf-8").splitlines()[:4]):
            if row and row[0] == "Account Number":
                accounts.setdefault(row[1], "csv")
    return [{"iban": k, "statement_format": v} for k, v in accounts.items()]


def arabic_speakers() -> set[str]:
    """Contacts who wrote to us in Arabic (emails_ar.json, language 'ar')."""
    path = CORPUS / "emails/emails_ar.json"
    if not path.exists():
        return set()
    mails = json.loads(path.read_text(encoding="utf-8"))
    return {m["from"] for m in mails if m.get("language") == "ar"}


def build() -> dict[str, Any]:
    meta = json.loads((CORPUS / "CORPUS.json").read_text(encoding="utf-8"))
    customers = load_customers()
    speakers = arabic_speakers()
    add_crm(customers)
    for n, c in enumerate(sorted(customers.values(), key=lambda c: c["erp_id"]), start=1):
        c["trn"] = f"1000000000000{n:02d}"
        c["aliases"] = sorted({short_name(c["name"])} - {c["name"]})
        c["parent_code"] = None
        c["preferred_language"] = "en"
    add_groups(customers)
    return {
        "as_of_date": meta["as_of_date"],
        "tenant": {
            "slug": meta["tenant_slug"],
            "name": meta["seller"],
            "trn": "100000000000099",
            "currency": "AED",
            "timezone": "Asia/Dubai",
            "bank_account_iban": tenant_iban(),
            "bank_accounts": bank_accounts(),
            "invoice_number_pattern": r"INV-\d{4}-\d{4}",
            "ar_mailbox": f"ar@{meta['tenant_slug']}-distribution.example.com",
        },
        "customers": sorted(customers.values(), key=lambda c: c["erp_id"]),
        "contacts": [
            {**c, "preferred_language": "ar" if c["email"] in speakers else "en"}
            for c in load_contacts(customers)
        ],
    }


def main() -> None:
    data = build()
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    OUT.write_text(text, encoding="utf-8", newline="\n")  # LF on Windows too
    print(
        f"wrote {OUT.relative_to(CORPUS.parent)}: {len(data['customers'])} customers, "
        f"{len(data['contacts'])} contacts, as of {data['as_of_date']}"
    )


if __name__ == "__main__":
    main()
