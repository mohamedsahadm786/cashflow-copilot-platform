"""Load the demo corpus into an Odoo 19 through its JSON-2 API (phase 1.6; moved here in 6.6).

    make odoo-seed                                   (the laptop's `erp` profile)
    python -m cashflow.connectors.odoo.demo_seed     (ODOO_URL, ODOO_DB, ODOO_ADMIN_API_KEY)

The in-cluster Odoo on EKS gets the same data from the seed Job (`cashflow.demo.cloud_seed`),
so this lives in the package (it ships in the signed image) instead of a script beside the
corpus. What it creates, and finds again on a second run (safe to run twice):
  1. the 10 customers of corpus/master_data.json as companies (res.partner, ref = code);
  2. their contacts as child partners (the e-mail allowlist the app syncs later);
  3. the 100 invoices of corpus/odoo_seeds/invoices.json as posted customer invoices
     (account.move) with the corpus numbers (INV-2026-0001 ...), dates, due dates and lines;
  4. a payment for every invoice the corpus marks "paid", on its paid date;
  5. a check: Odoo's totals equal the corpus amounts.

Lines have no tax: the corpus amounts are the invoice totals, and the reconciliation tests
compare against them. Uses the admin's key (ODOO_ADMIN_API_KEY): seeding needs rights the
connector's integration user doesn't have, and shouldn't.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import ConnectorError
from cashflow.connectors.odoo.client import OdooClient


class SeedCheckError(Exception):
    """Odoo's data doesn't match the corpus after seeding."""


@dataclass(frozen=True, slots=True)
class SeedResult:
    customers: int
    customers_new: int
    contacts_new: int
    invoices: int
    invoices_new: int
    payments_new: int
    states: dict[str, int]


def corpus_inputs(root: Path = REPO_ROOT) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(master data, invoices) from the corpus under `root` (the repo, or /seed in the Job)."""
    master: dict[str, Any] = json.loads(
        (root / "corpus" / "master_data.json").read_text(encoding="utf-8")
    )
    invoices: list[dict[str, Any]] = json.loads(
        (root / "corpus" / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8")
    )
    return master, invoices


async def _find(
    odoo: OdooClient, model: str, domain: list[Any], fields: list[str] | None = None
) -> list[dict[str, Any]]:
    return await odoo.search_read(model, domain, fields or ["id"])


async def seed_odoo(
    odoo: OdooClient, master: dict[str, Any], invoices: list[dict[str, Any]]
) -> SeedResult:
    uae = (await _find(odoo, "res.country", [["code", "=", "AE"]]))[0]["id"]
    aed = (await _find(odoo, "res.currency", [["name", "=", "AED"]]))[0]["id"]

    # Payment terms "N Days" (Odoo ships 15/21/30/45; 60 is created here).
    term_of: dict[int, int] = {}
    for days in sorted({c["payment_terms_days"] for c in master["customers"]}):
        found = await _find(odoo, "account.payment.term", [["name", "=", f"{days} Days"]])
        if found:
            term_of[days] = found[0]["id"]
        else:
            line = {"value": "percent", "value_amount": 100.0, "nb_days": days}
            (term_of[days],) = await odoo.call(
                "account.payment.term",
                "create",
                vals_list=[
                    {
                        "name": f"{days} Days",
                        "line_ids": [[0, 0, {**line, "delay_type": "days_after"}]],
                    }
                ],
            )

    # 1. customers (parents first, so groups can point at them)
    partner_of: dict[str, int] = {}
    customers_new = 0
    for c in sorted(master["customers"], key=lambda c: c["parent_code"] is not None):
        values = {
            "name": c["name"],
            "ref": c["code"],
            "is_company": True,
            "customer_rank": 1,
            "vat": c["trn"],
            "country_id": uae,
            "street": c["address"],
            "city": c["city"],
            "phone": c["phone"],
            "website": c["website"],
            "lang": "ar_001" if c["preferred_language"] == "ar" else "en_US",
            "parent_id": partner_of.get(c["parent_code"]) if c["parent_code"] else False,
            "property_payment_term_id": term_of[c["payment_terms_days"]],
        }
        found = await _find(
            odoo, "res.partner", [["ref", "=", c["code"]], ["is_company", "=", True]]
        )
        if found:
            partner_of[c["code"]] = found[0]["id"]
            await odoo.call("res.partner", "write", ids=[found[0]["id"]], vals=values)
        else:
            (partner_of[c["code"]],) = await odoo.call("res.partner", "create", vals_list=[values])
            customers_new += 1

    # 2. contacts
    contacts_new = 0
    for person in master["contacts"]:
        parent = partner_of[person["customer_code"]]
        domain = [["parent_id", "=", parent], ["email", "=", person["email"]]]
        if await _find(odoo, "res.partner", domain):
            continue
        contact = {
            "parent_id": parent,
            "type": "contact",
            "name": person["name"],
            "email": person["email"],
            "function": person["title"],
            "phone": person["phone"],
        }
        await odoo.call("res.partner", "create", vals_list=[contact])
        contacts_new += 1

    # 3. invoices, posted, with the corpus numbers
    invoices_new = 0
    move_of: dict[str, dict[str, Any]] = {}
    for inv in invoices:
        found = await _find(
            odoo,
            "account.move",
            [["move_type", "=", "out_invoice"], ["name", "=", inv["invoice_number"]]],
            ["id", "state", "payment_state"],
        )
        if found:
            move_of[inv["invoice_number"]] = found[0]
            continue
        lines = [
            [
                0,
                0,
                {
                    "name": line["description"],
                    "quantity": line["quantity"],
                    "price_unit": line["unit_price_aed"],
                    "tax_ids": [[6, 0, []]],
                },
            ]
            for line in inv["line_items"]
        ]
        (move_id,) = await odoo.call(
            "account.move",
            "create",
            vals_list=[
                {
                    "move_type": "out_invoice",
                    "partner_id": partner_of[inv["customer_code"]],
                    "invoice_date": inv["issued_date"],
                    "invoice_date_due": inv["due_date"],
                    # No term on the invoice: the corpus due date is kept as it is.
                    "invoice_payment_term_id": False,
                    "currency_id": aed,
                    "invoice_line_ids": lines,
                }
            ],
        )
        # A name set on the draft is kept when posting (instead of Odoo's INV/2026/00001).
        await odoo.call(
            "account.move", "write", ids=[move_id], vals={"name": inv["invoice_number"]}
        )
        await odoo.call("account.move", "action_post", ids=[move_id])
        move_of[inv["invoice_number"]] = {"id": move_id, "payment_state": "not_paid"}
        invoices_new += 1

    # 4. payments for the invoices the corpus marks paid
    payments_new = 0
    for inv in invoices:
        move = move_of[inv["invoice_number"]]
        if inv["status_label"] != "paid" or move["payment_state"] in ("paid", "in_payment"):
            continue
        context = {"active_model": "account.move", "active_ids": [move["id"]]}
        (wizard,) = await odoo.call(
            "account.payment.register",
            "create",
            vals_list=[{"payment_date": inv["paid_date"]}],
            context=context,
        )
        await odoo.call(
            "account.payment.register", "action_create_payments", ids=[wizard], context=context
        )
        payments_new += 1

    # 5. the totals Odoo computed equal the corpus amounts
    rows = await _find(
        odoo,
        "account.move",
        [["move_type", "=", "out_invoice"], ["name", "like", "INV-2026-"]],
        ["name", "amount_total", "payment_state"],
    )
    expected = {i["invoice_number"]: i["amount_aed"] for i in invoices}
    wrong = [
        r["name"] for r in rows if abs(r["amount_total"] - expected.get(r["name"], -1)) > 0.005
    ]
    if wrong or len(rows) != len(invoices):
        raise SeedCheckError(f"{len(rows)} invoices in Odoo, totals differ for {wrong[:5]}")
    states: dict[str, int] = {}
    for r in rows:
        states[r["payment_state"]] = states.get(r["payment_state"], 0) + 1
    return SeedResult(
        customers=len(partner_of),
        customers_new=customers_new,
        contacts_new=contacts_new,
        invoices=len(rows),
        invoices_new=invoices_new,
        payments_new=payments_new,
        states=states,
    )


def describe(r: SeedResult) -> str:
    return (
        f"customers: {r.customers} ({r.customers_new} new); contacts: {r.contacts_new} new; "
        f"invoices: {r.invoices} ({r.invoices_new} new); payments: {r.payments_new} new; "
        f"check: every total matches the corpus, payment states {r.states}"
    )


async def run(url: str, database: str, admin_key: str, root: Path = REPO_ROOT) -> SeedResult:
    master, invoices = corpus_inputs(root)
    odoo = OdooClient(url, database, admin_key)
    try:
        return await seed_odoo(odoo, master, invoices)
    finally:
        await odoo.aclose()


def env_value(key: str, env_file: Path = REPO_ROOT / ".env") -> str:
    """The environment first (the Job, `make odoo-init-test`), else the laptop's .env line."""
    if os.environ.get(key):
        return os.environ[key]
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == key:
                return value.strip()
    return ""


def main() -> int:
    values = {k: env_value(k) for k in ("ODOO_URL", "ODOO_DB", "ODOO_ADMIN_API_KEY")}
    missing = [k for k, v in values.items() if not v]
    if missing:
        print(f"set {', '.join(missing)} (in .env: run make odoo-init first)")
        return 2
    try:
        result = asyncio.run(
            run(values["ODOO_URL"], values["ODOO_DB"], values["ODOO_ADMIN_API_KEY"])
        )
    except (ConnectorError, SeedCheckError) as exc:
        print(f"odoo seed failed: {exc}")
        return 1
    print(describe(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
