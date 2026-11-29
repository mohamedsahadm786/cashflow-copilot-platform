"""Generate the demo CRM (phase 4.0): `corpus/crm/salesforce_seed.json`, from master_data.json.

What a Salesforce org of the demo seller (Rimalcrest Distribution LLC) holds:
- **11 accounts**: the 10 corpus customers, each carrying its customer `code` in the External
  ID field `Cashflow_Customer_Code__c` (the link), plus **one prospect with no code** (not a
  customer in the ERP: the sync must ignore it, however big its deal);
- **contacts**: every master-data contact of the customer (the same people the ERP holds:
  `in_erp: true`) plus **one CRM-only person per customer** (`in_erp: false`, an address that
  is NOT in master_data.json: the test that a CRM contact never reaches the allowlist uses
  one of these);
- **15 opportunities** with realistic AED amounts and Salesforce's standard stages. Exactly
  one case of each kind the demo needs (`case`):

  | case        | customer             | amount           | stage / close date       | outcome     |
  |-------------|----------------------|------------------|--------------------------|-------------|
  | hold        | abudhabihospitality  | AED 245,000.00   | Negotiation, today + 77  | sales hold  |
  | far         | oasisbuilding        | AED 180,000.00   | Proposal, today + 154    | no hold     |
  | small       | alrahma              | AED 85,000.00    | Needs Analysis, + 35     | no hold     |
  | won         | dubaifashion         | AED 310,000.00   | Closed Won, today - 12   | no hold     |
  | not_aed     | novalogistics        | USD 60,000.00    | Qualification, + 42      | one task    |
  | unlinked    | (the prospect)       | AED 400,000.00   | Value Proposition, + 30  | ignored     |

  The nine others are all `none` (open below AED 100,000, or closed): one hold in the demo.

**Dates.** Every date is absolute, relative to CORPUS.json's `as_of_date` (2026-11-10), so
`make corpus-repair AS_OF=…` moves them with the rest of the corpus. The hold rule itself
uses the **real UAE date** (never a date from outside), so the tools that put this seed in
front of the rule (`make sf-seed`, the dev-only `fake://corpus` CRM) first move every date by
the whole weeks between `as_of_date` and today. After a seed the cases stay right for 63
days (the `far` deal enters the 90-day window on day 64); `make sf-seed --yes` again moves
them back (it is idempotent). A seed on 1 Dec 2026 is right until 2 Feb 2027; seeding again
before each demo keeps it right through May 2027 and after.

**Owners.** Account owners are three Rimalcrest salespeople (`example.com` addresses). A
Developer Edition org has two Salesforce user licences, so `make sf-seed` cannot create them:
in the real org every account is owned by the admin who seeds it (the runbook says so).

Deterministic: running it again writes an identical file.

Usage (from the repo root):
    uv run --no-project corpus/tools/generate_crm.py
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

CORPUS = Path(__file__).resolve().parents[1]
OUT = CORPUS / "crm" / "salesforce_seed.json"
SELLER_DOMAIN = "rimalcrest-distribution.example.com"
EXTERNAL_ID_FIELD = "Cashflow_Customer_Code__c"

OWNERS = {
    "rania": {"name": "Rania Haddad", "email": f"rania.haddad@{SELLER_DOMAIN}"},
    "karim": {"name": "Karim Nassar", "email": f"karim.nassar@{SELLER_DOMAIN}"},
    "meera": {"name": "Meera Pillai", "email": f"meera.pillai@{SELLER_DOMAIN}"},
}
# code → (owner, Rating, Type). Types and ratings are Salesforce's standard picklist values.
ACCOUNTS: dict[str, tuple[str, str, str]] = {
    "techmart": ("karim", "Warm", "Customer - Channel"),
    "gulfstars": ("karim", "Cold", "Customer - Direct"),
    "alrahma": ("meera", "Warm", "Customer - Direct"),
    "dubaifashion": ("rania", "Hot", "Customer - Direct"),
    "emiratesretail": ("rania", "Hot", "Customer - Direct"),
    "sharjahindustrial": ("meera", "Warm", "Customer - Direct"),
    "abudhabihospitality": ("rania", "Hot", "Customer - Direct"),
    "alnoormedical": ("meera", "Warm", "Customer - Direct"),
    "oasisbuilding": ("karim", "Hot", "Customer - Direct"),
    "novalogistics": ("karim", "Cold", "Customer - Channel"),
}
PROSPECT = {
    "key": "prospect-desertpearl",
    "name": "Desert Pearl Events LLC",
    "owner": "rania",
    "rating": "Hot",
    "type": "Prospect",
    "domain": "desertpearl-events.example.com",
}
# One CRM-only person per customer (never in master_data.json): code → (first, last, title).
CRM_ONLY: dict[str, tuple[str, str, str]] = {
    "techmart": ("Nadia", "Farouk", "Category Manager"),
    "gulfstars": ("Arjun", "Menon", "Purchasing Executive"),
    "alrahma": ("Huda", "Al Ketbi", "Supply Chain Coordinator"),
    "dubaifashion": ("Lina", "Haddad", "Merchandising Lead"),
    "emiratesretail": ("Faris", "Al Nuaimi", "Group Strategy Manager"),
    "sharjahindustrial": ("Rashed", "Al Qasimi", "Plant Manager"),
    "abudhabihospitality": ("Mariam", "Al Mazrouei", "Refurbishment Project Lead"),
    "alnoormedical": ("Samir", "Haddad", "Tender Specialist"),
    "oasisbuilding": ("Omar", "Bin Hamad", "Site Procurement Officer"),
    "novalogistics": ("Elena", "Petrova", "Key Account Manager"),
}
# (key, account, name, amount, currency, stage, close in days from as_of, case)
OPPORTUNITIES: tuple[tuple[str, str, str, str, str, str, int, str], ...] = (
    ("opp-hold", "abudhabihospitality", "Grand Corniche hotel refit: bulk supply",
     "245000.00", "AED", "Negotiation/Review", 77, "hold"),
    ("opp-far", "oasisbuilding", "Al Reem towers phase 2 materials",
     "180000.00", "AED", "Proposal/Price Quote", 154, "far"),
    ("opp-small", "alrahma", "Ramadan 2027 dry goods programme",
     "85000.00", "AED", "Needs Analysis", 35, "small"),
    ("opp-won", "dubaifashion", "Spring collection display fixtures",
     "310000.00", "AED", "Closed Won", -12, "won"),
    ("opp-usd", "novalogistics", "JAFZA warehouse racking (USD contract)",
     "60000.00", "USD", "Qualification", 42, "not_aed"),
    ("opp-prospect", PROSPECT["key"], "Expo season event supplies",
     "400000.00", "AED", "Value Proposition", 30, "unlinked"),
    ("opp-techmart-lost", "techmart", "Northern Emirates store roll-out",
     "120000.00", "AED", "Closed Lost", -30, "none"),
    ("opp-techmart-small", "techmart", "Demo units Q1",
     "18000.00", "AED", "Prospecting", 7, "none"),
    ("opp-gulfstars", "gulfstars", "Annual consumables contract",
     "45000.00", "AED", "Value Proposition", 60, "none"),
    ("opp-emirates", "emiratesretail", "Group head office fit-out extras",
     "95000.00", "AED", "Proposal/Price Quote", 20, "none"),
    ("opp-sharjah", "sharjahindustrial", "Spare parts framework 2027",
     "60000.00", "AED", "Id. Decision Makers", 100, "none"),
    ("opp-alnoor", "alnoormedical", "Clinic consumables top-up",
     "28500.00", "AED", "Perception Analysis", 14, "none"),
    ("opp-adh-small", "abudhabihospitality", "Banquet linen replacement",
     "72000.00", "AED", "Qualification", 50, "none"),
    ("opp-oasis-won", "oasisbuilding", "Showroom flooring order",
     "40000.00", "AED", "Closed Won", -40, "none"),
    ("opp-nova-aed", "novalogistics", "Fleet depot shelving",
     "30000.00", "AED", "Needs Analysis", 25, "none"),
)  # fmt: skip


SALUTATIONS = ("Dr.", "Mr.", "Ms.", "Mrs.", "Prof.")


def _split(name: str) -> tuple[str | None, str, str]:
    """Salesforce stores Salutation / FirstName / LastName; its Name joins them:
    "Dr. Riyad Sabbagh" → ("Dr.", "Riyad", "Sabbagh"), "Khalid Al Mansoori" → (None, "Khalid",
    "Al Mansoori")."""
    words = name.split()
    salutation = words.pop(0) if words[0] in SALUTATIONS else None
    return salutation, words[0], " ".join(words[1:])


def build(master: dict[str, Any]) -> dict[str, Any]:
    today = date.fromisoformat(master["as_of_date"])
    customers = {c["code"]: c for c in master["customers"]}
    accounts: list[dict[str, Any]] = []
    for code, (owner, rating, kind) in ACCOUNTS.items():
        accounts.append(
            {
                "key": code,
                "name": customers[code]["name"],
                EXTERNAL_ID_FIELD: code,
                "owner": OWNERS[owner],
                "rating": rating,
                "type": kind,
            }
        )
    accounts.append(
        {
            "key": PROSPECT["key"],
            "name": PROSPECT["name"],
            EXTERNAL_ID_FIELD: None,
            "owner": OWNERS[PROSPECT["owner"]],
            "rating": PROSPECT["rating"],
            "type": PROSPECT["type"],
        }
    )

    contacts: list[dict[str, Any]] = []
    for person in sorted(master["contacts"], key=lambda p: (p["customer_code"], p["email"])):
        salutation, first, last = _split(person["name"])
        contacts.append(
            {
                "key": f"contact-{person['email'].split('@')[0]}",
                "account": person["customer_code"],
                "salutation": salutation,
                "first_name": first,
                "last_name": last,
                "email": person["email"].lower(),
                "title": person["title"],
                "in_erp": True,
            }
        )
    for code, (first, last, title) in CRM_ONLY.items():
        domain = next(
            p["email"].split("@")[1] for p in master["contacts"] if p["customer_code"] == code
        )
        local = f"{first}.{last}".lower().replace(" ", "")
        contacts.append(
            {
                "key": f"contact-crm-{code}",
                "account": code,
                "salutation": None,
                "first_name": first,
                "last_name": last,
                "email": f"{local}@{domain}",
                "title": title,
                "in_erp": False,
            }
        )
    contacts.append(
        {
            "key": "contact-crm-desertpearl",
            "account": PROSPECT["key"],
            "salutation": None,
            "first_name": "Yara",
            "last_name": "Saleh",
            "email": f"yara.saleh@{PROSPECT['domain']}",
            "title": "Events Director",
            "in_erp": False,
        }
    )

    opportunities = [
        {
            "key": key,
            "account": account,
            "name": name,
            "amount": amount,
            "currency": currency,
            "stage": stage,
            "close_date": (today + timedelta(days=days)).isoformat(),
            "case": case,
        }
        for key, account, name, amount, currency, stage, days, case in OPPORTUNITIES
    ]
    return {
        "schema": "cashflow.corpus.crm.SalesforceSeed",
        "as_of_date": today.isoformat(),
        "external_id_field": EXTERNAL_ID_FIELD,
        "note": (
            "Derived from master_data.json by corpus/tools/generate_crm.py; do not edit by "
            "hand. Dates are relative to as_of_date; tools that load it into a CRM move them "
            "by whole weeks to today first."
        ),
        "accounts": accounts,
        "contacts": contacts,
        "opportunities": opportunities,
    }


def main() -> None:
    master = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
    seed = build(master)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(seed, indent=2, ensure_ascii=False) + "\n"
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(
        f"wrote {OUT.relative_to(CORPUS.parent)}: {len(seed['accounts'])} accounts, "
        f"{len(seed['contacts'])} contacts, {len(seed['opportunities'])} opportunities"
    )


if __name__ == "__main__":
    main()
