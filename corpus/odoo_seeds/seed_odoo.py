#!/usr/bin/env python3
"""
seed_odoo.py — Cashflow Copilot demo data loader for Odoo
==========================================================
Reads invoices.json from the same directory and seeds an Odoo instance with:
  1. 10 customer partners (created if not already present)
  2. 100 customer invoices as account.move records
  3. Payments registered for invoices with status_label == "paid"

Configuration via environment variables:
  ODOO_URL       e.g. http://localhost:8069
  ODOO_DB        e.g. cashflow_demo
  ODOO_USER      e.g. admin
  ODOO_PASSWORD  e.g. admin

Usage:
  pip install odoorpc
  ODOO_URL=http://localhost:8069 ODOO_DB=cashflow_demo \
    ODOO_USER=admin ODOO_PASSWORD=admin python seed_odoo.py
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

try:
    import odoorpc
except ImportError:
    print("ERROR: odoorpc not installed. Run: pip install odoorpc")
    sys.exit(1)

# ── Config ────────────────────────────────────────────────────────────────────
ODOO_URL      = os.environ.get("ODOO_URL",      "http://localhost:8069")
ODOO_DB       = os.environ.get("ODOO_DB",       "cashflow_demo")
ODOO_USER     = os.environ.get("ODOO_USER",     "admin")
ODOO_PASSWORD = os.environ.get("ODOO_PASSWORD", "admin")

SCRIPT_DIR = Path(__file__).parent
INVOICES_FILE = SCRIPT_DIR / "invoices.json"

# ── Helpers ───────────────────────────────────────────────────────────────────

def connect_odoo():
    """Connect and authenticate to Odoo. Returns odoo instance."""
    from urllib.parse import urlparse
    parsed = urlparse(ODOO_URL)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 8069)
    protocol = "jsonrpc+ssl" if parsed.scheme == "https" else "jsonrpc"

    print(f"Connecting to Odoo at {ODOO_URL} (db={ODOO_DB}, user={ODOO_USER})...")
    odoo = odoorpc.ODOO(host, protocol=protocol, port=port)
    odoo.login(ODOO_DB, ODOO_USER, ODOO_PASSWORD)
    print("Connected successfully.\n")
    return odoo


def get_or_create_partner(odoo, customer: dict) -> int:
    """Return Odoo res.partner id for a customer, creating if absent."""
    Partner = odoo.env["res.partner"]
    existing = Partner.search([("ref", "=", customer["customer_code"])])
    if existing:
        print(f"  Partner exists: {customer['customer_name']} (id={existing[0]})")
        return existing[0]

    partner_id = Partner.create({
        "name": customer["customer_name"],
        "ref": customer["customer_code"],
        "customer_rank": 1,
        "is_company": True,
        "street": "",
        "city": "",
        "country_id": odoo.env["res.country"].search([("code", "=", "AE")])[0],
        "lang": "en_US",
    })
    print(f"  Created partner: {customer['customer_name']} (id={partner_id})")
    return partner_id


def get_invoice_by_name(odoo, invoice_number: str):
    """Search for an existing invoice by name/ref. Returns list of ids."""
    Move = odoo.env["account.move"]
    return Move.search([
        ("name", "=", invoice_number),
        ("move_type", "=", "out_invoice"),
    ])


def get_aed_currency_id(odoo) -> int:
    """Return the id of AED currency in Odoo."""
    Currency = odoo.env["res.currency"]
    ids = Currency.search([("name", "=", "AED")])
    if not ids:
        raise RuntimeError("AED currency not found in Odoo. Please activate it first.")
    return ids[0]


def get_income_account_id(odoo) -> int:
    """Return a default revenue account id (400000 type income)."""
    Account = odoo.env["account.account"]
    ids = Account.search([("account_type", "=", "income")], limit=1)
    if not ids:
        raise RuntimeError("No income account found. Ensure chart of accounts is installed.")
    return ids[0]


def create_invoice(odoo, inv: dict, partner_id: int, currency_id: int, income_account_id: int) -> int:
    """Create an account.move (customer invoice) and post it. Returns move id."""
    Move = odoo.env["account.move"]

    invoice_lines = []
    for li in inv["line_items"]:
        invoice_lines.append((0, 0, {
            "name": li["description"],
            "quantity": li["quantity"],
            "price_unit": li["unit_price_aed"],
            "account_id": income_account_id,
        }))

    move_id = Move.create({
        "move_type": "out_invoice",
        "name": inv["invoice_number"],
        "partner_id": partner_id,
        "currency_id": currency_id,
        "invoice_date": inv["issued_date"],
        "invoice_date_due": inv["due_date"],
        "ref": inv["invoice_number"],
        "invoice_line_ids": invoice_lines,
    })

    # Confirm / post the invoice
    move = odoo.env["account.move"].browse(move_id)
    move.action_post()

    return move_id


def register_payment(odoo, move_id: int, paid_date: str, amount: float, currency_id: int):
    """Register a full payment for a posted invoice."""
    move = odoo.env["account.move"].browse(move_id)

    # Use the payment register wizard
    ctx = {
        "active_model": "account.move",
        "active_ids": [move_id],
        "active_id": move_id,
    }
    wizard_obj = odoo.env["account.payment.register"].with_context(**ctx)
    wizard_id = wizard_obj.create({
        "payment_date": paid_date,
        "amount": amount,
        "currency_id": currency_id,
        "communication": move.name,
    })
    wizard = odoo.env["account.payment.register"].browse(wizard_id)
    wizard.action_create_payments()


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    # Load invoices
    if not INVOICES_FILE.exists():
        print(f"ERROR: {INVOICES_FILE} not found.")
        sys.exit(1)

    with open(INVOICES_FILE, encoding="utf-8") as f:
        invoices = json.load(f)

    print(f"Loaded {len(invoices)} invoices from {INVOICES_FILE}\n")

    # Connect
    try:
        odoo = connect_odoo()
    except Exception as e:
        print(f"ERROR connecting to Odoo: {e}")
        sys.exit(1)

    currency_id = get_aed_currency_id(odoo)
    income_account_id = get_income_account_id(odoo)

    # Build partner map (customer_code -> partner_id)
    print("── Step 1: Ensuring partners exist ──────────────────────────────────")
    partner_map = {}
    seen_codes = {}
    for inv in invoices:
        code = inv["customer_code"]
        if code not in seen_codes:
            seen_codes[code] = inv
    for code, inv in seen_codes.items():
        pid = get_or_create_partner(odoo, inv)
        partner_map[code] = pid
    print()

    # Seed invoices
    print("── Step 2: Creating and posting invoices ────────────────────────────")
    created = 0
    skipped = 0
    errors = 0

    for inv in invoices:
        inv_num = inv["invoice_number"]

        # Idempotency: skip if already exists
        existing = get_invoice_by_name(odoo, inv_num)
        if existing:
            print(f"  SKIP  {inv_num} — already exists (id={existing[0]})")
            skipped += 1
            continue

        partner_id = partner_map[inv["customer_code"]]

        try:
            move_id = create_invoice(odoo, inv, partner_id, currency_id, income_account_id)
            print(f"  CREATE {inv_num} | {inv['customer_name']:<35} | AED {inv['amount_aed']:>10,.2f} | {inv['aging_status']:<15} (move_id={move_id})")
            created += 1

            # Register payment if paid
            if inv["status_label"] == "paid" and inv.get("paid_date"):
                try:
                    register_payment(odoo, move_id, inv["paid_date"], inv["amount_aed"], currency_id)
                    print(f"         └─ Payment registered on {inv['paid_date']}")
                except Exception as pe:
                    print(f"         └─ WARNING: Payment failed: {pe}")

        except Exception as e:
            print(f"  ERROR  {inv_num}: {e}")
            errors += 1

    print()
    print("── Summary ──────────────────────────────────────────────────────────")
    print(f"  Created : {created}")
    print(f"  Skipped : {skipped} (already existed)")
    print(f"  Errors  : {errors}")
    print("Done.")


if __name__ == "__main__":
    main()
