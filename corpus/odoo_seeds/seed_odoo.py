#!/usr/bin/env python3
"""Load the demo corpus into the erp-profile Odoo 19, through its JSON-2 API.

What it creates (and finds again on a second run, so it is safe to run twice):
  1. the 10 customers of corpus/master_data.json as companies (res.partner, ref = code);
  2. their contacts as child partners (the e-mail allowlist the app will sync later);
  3. the 100 invoices of invoices.json as posted customer invoices (account.move) with the
     corpus numbers (INV-2026-0001 ...), dates, due dates and lines;
  4. a payment for every invoice the corpus marks "paid", on its paid date.

Lines have no tax: the corpus amounts are the invoice totals, and the reconciliation tests
compare against them. Uses the admin key (ODOO_ADMIN_API_KEY): seeding needs rights the
connector's integration user doesn't have, and shouldn't.

Usage (repo root, after `make odoo-init`):  make odoo-seed
Standard library only: runs with `uv run --no-project`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def _env(key: str) -> str:
    if os.environ.get(key):
        return os.environ[key]
    m = re.search(rf"^{key}=(.*)$", (ROOT / ".env").read_text(encoding="utf-8"), re.MULTILINE)
    if not m or not m.group(1).strip():
        sys.exit(f"{key} is not set (run make odoo-init)")
    return m.group(1).strip()


URL, DB, KEY = _env("ODOO_URL"), _env("ODOO_DB"), _env("ODOO_ADMIN_API_KEY")


def call(model: str, method: str, **body: Any) -> Any:
    """POST /json/2/<model>/<method>: one call, one transaction on the Odoo side."""
    request = urllib.request.Request(
        f"{URL}/json/2/{model}/{method}",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"bearer {KEY}",
            "X-Odoo-Database": DB,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail = json.loads(exc.read() or b"{}")
        sys.exit(f"{model}.{method} failed ({exc.code}): {detail.get('message', detail)}")


def find(model: str, domain: list[Any], fields: list[str] | None = None) -> list[dict[str, Any]]:
    return call(model, "search_read", domain=domain, fields=fields or ["id"])


def main() -> None:
    master = json.loads((ROOT / "corpus" / "master_data.json").read_text(encoding="utf-8"))
    invoices = json.loads((HERE / "invoices.json").read_text(encoding="utf-8"))
    uae = find("res.country", [["code", "=", "AE"]])[0]["id"]
    aed = find("res.currency", [["name", "=", "AED"]])[0]["id"]

    # Payment terms "N Days" (Odoo ships 15/21/30/45; 60 is created here).
    term_of: dict[int, int] = {}
    for days in sorted({c["payment_terms_days"] for c in master["customers"]}):
        found = find("account.payment.term", [["name", "=", f"{days} Days"]])
        term_of[days] = found[0]["id"] if found else call(
            "account.payment.term",
            "create",
            vals_list=[
                {
                    "name": f"{days} Days",
                    "line_ids": [[0, 0, {"value": "percent", "value_amount": 100.0,
                                         "nb_days": days, "delay_type": "days_after"}]],
                }
            ],
        )[0]

    # 1. customers (parents first, so groups can point at them)
    partner_of: dict[str, int] = {}
    created = 0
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
        found = find("res.partner", [["ref", "=", c["code"]], ["is_company", "=", True]])
        if found:
            partner_of[c["code"]] = found[0]["id"]
            call("res.partner", "write", ids=[found[0]["id"]], vals=values)
        else:
            partner_of[c["code"]] = call("res.partner", "create", vals_list=[values])[0]
            created += 1
    print(f"customers: {len(partner_of)} ({created} new)")

    # 2. contacts
    created = 0
    for person in master["contacts"]:
        parent = partner_of[person["customer_code"]]
        if find("res.partner", [["parent_id", "=", parent], ["email", "=", person["email"]]]):
            continue
        call(
            "res.partner",
            "create",
            vals_list=[
                {
                    "parent_id": parent,
                    "type": "contact",
                    "name": person["name"],
                    "email": person["email"],
                    "function": person["title"],
                    "phone": person["phone"],
                }
            ],
        )
        created += 1
    print(f"contacts: {len(master['contacts'])} ({created} new)")

    # 3. invoices, posted, with the corpus numbers
    created = 0
    move_of: dict[str, dict[str, Any]] = {}
    for inv in invoices:
        found = find(
            "account.move",
            [["move_type", "=", "out_invoice"], ["name", "=", inv["invoice_number"]]],
            ["id", "state", "payment_state"],
        )
        if found:
            move_of[inv["invoice_number"]] = found[0]
            continue
        move_id = call(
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
                    "invoice_line_ids": [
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
                    ],
                }
            ],
        )[0]
        # A name set on the draft is kept when posting (instead of Odoo's INV/2026/00001).
        call("account.move", "write", ids=[move_id], vals={"name": inv["invoice_number"]})
        call("account.move", "action_post", ids=[move_id])
        move_of[inv["invoice_number"]] = {"id": move_id, "state": "posted", "payment_state": "not_paid"}
        created += 1
    print(f"invoices: {len(move_of)} ({created} new)")

    # 4. payments for the invoices the corpus marks paid
    paid = 0
    for inv in invoices:
        move = move_of[inv["invoice_number"]]
        if inv["status_label"] != "paid" or move["payment_state"] in ("paid", "in_payment"):
            continue
        context = {"active_model": "account.move", "active_ids": [move["id"]]}
        wizard = call(
            "account.payment.register",
            "create",
            vals_list=[{"payment_date": inv["paid_date"]}],
            context=context,
        )[0]
        call("account.payment.register", "action_create_payments", ids=[wizard], context=context)
        paid += 1
    print(f"payments: {paid} new")

    # Check: the totals Odoo computed equal the corpus amounts.
    rows = find(
        "account.move",
        [["move_type", "=", "out_invoice"], ["name", "like", "INV-2026-"]],
        ["name", "amount_total", "payment_state"],
    )
    expected = {i["invoice_number"]: i["amount_aed"] for i in invoices}
    wrong = [r["name"] for r in rows if abs(r["amount_total"] - expected[r["name"]]) > 0.005]
    if wrong or len(rows) != len(invoices):
        sys.exit(f"check failed: {len(rows)} invoices in Odoo, totals differ for {wrong[:5]}")
    states: dict[str, int] = {}
    for r in rows:
        states[r["payment_state"]] = states.get(r["payment_state"], 0) + 1
    print(f"check: {len(rows)} invoices, every total matches the corpus; payment states {states}")


if __name__ == "__main__":
    main()
