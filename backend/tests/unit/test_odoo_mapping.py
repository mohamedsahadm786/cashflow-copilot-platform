"""Odoo → our DTOs for the cases the demo data never has: money registered but not yet
reconciled (`in_payment`), a reversed (credited) and a cancelled invoice, 5 % VAT lines,
capital letters in an e-mail, a month-end payment term. A fake Odoo answers by URL."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

import httpx2

from cashflow.connectors.odoo import OdooConnector
from cashflow.connectors.odoo.client import OdooClient
from cashflow.db.enums import InvoiceStatus, Language


def _move(i: int, state: str, payment_state: str, residual: float) -> dict[str, Any]:
    return {
        "id": i,
        "name": f"INV-2026-90{i:02d}",
        "commercial_partner_id": [7, "Al Noor Medical"],
        "invoice_date": "2026-10-01",
        "invoice_date_due": "2026-10-31",
        "currency_id": [129, "AED"],
        "amount_total": 1050.0,
        "amount_residual": residual,
        "payment_state": payment_state,
        "state": state,
        "write_date": f"2026-11-14 10:00:0{i}",
        "invoice_line_ids": [100 + i],
    }


MOVES = [
    _move(1, "posted", "in_payment", 0.0),
    _move(2, "posted", "reversed", 0.0),
    _move(3, "cancel", "not_paid", 1050.0),
    _move(4, "posted", "partial", 50.0),
]
LINE = {
    "name": "Ultrasound gel, case of 12",
    "quantity": 2.0,
    "price_unit": 500.0,
    "price_subtotal": 1000.0,
    "price_total": 1050.0,
    "sequence": 10,
}
PARTNER = {
    "id": 7,
    "name": "Al Noor Medical",
    "vat": "100000000000007",
    "parent_id": False,
    "lang": "ar_001",
    "write_date": "2026-11-14 09:00:00",
    "property_payment_term_id": [6, "End of Following Month"],
    "child_ids": [70],
}


def _odoo(request: httpx2.Request) -> httpx2.Response:
    body = json.loads(request.content)
    path = request.url.path.removeprefix("/json/2/")
    if path == "account.move/search":
        return httpx2.Response(200, json=[m["id"] for m in MOVES])
    if path == "account.move/search_read":
        return httpx2.Response(200, json=MOVES)
    if path == "account.move.line/search_read":
        line_id = body["domain"][0][2][0]
        return httpx2.Response(200, json=[{**LINE, "id": line_id}])
    if path == "res.partner/search":
        return httpx2.Response(200, json=[7])
    if path == "res.partner/search_read":
        if body["domain"][0][2] == [7]:
            return httpx2.Response(200, json=[PARTNER])
        contact = {
            "id": 70,
            "name": "Hana",
            "email": "Hana.AlBlooshi@Example.AE",
            "function": False,
            "phone": False,
        }
        return httpx2.Response(200, json=[contact])
    if path == "account.payment.term.line/search_read":
        return httpx2.Response(
            200, json=[{"nb_days": 0, "delay_type": "days_after_end_of_next_month"}]
        )
    return httpx2.Response(404, json={"name": "werkzeug.NotFound"})


def _connector() -> OdooConnector:
    client = OdooClient("http://odoo.test", "db", "k", transport=httpx2.MockTransport(_odoo))
    return OdooConnector(client)


async def test_invoice_states_map_to_our_statuses() -> None:
    erp = _connector()
    rows = {r.number: r for r in [i async for i in erp.fetch_invoices(None)]}
    await erp.aclose()
    in_payment, reversed_, cancelled, partial = (rows[m["name"]] for m in MOVES)
    assert (in_payment.status, in_payment.open_amount) == (InvoiceStatus.PAID, Decimal("0.00"))
    assert reversed_.status is InvoiceStatus.CREDITED
    assert cancelled.status is InvoiceStatus.CANCELLED
    assert (partial.status, partial.open_amount) == (
        InvoiceStatus.PARTIALLY_PAID,
        Decimal("50.00"),
    )
    assert in_payment.updated_at == dt.datetime(2026, 11, 14, 10, 0, 1, tzinfo=dt.UTC)


async def test_vat_lines() -> None:
    erp = _connector()
    rows = [i async for i in erp.fetch_invoices(None)]
    first = rows[0]
    await erp.aclose()
    (line,) = first.lines
    assert (line.quantity, line.unit_price, line.vat_rate, line.line_total) == (
        Decimal("2.000"),
        Decimal("500.00"),
        Decimal("0.0500"),
        Decimal("1050.00"),
    )


async def test_customer_mapping() -> None:
    erp = _connector()
    (customer,) = [c async for c in erp.fetch_customers(None)]
    await erp.aclose()
    assert customer.erp_id == "7" and customer.trn == "100000000000007"
    assert customer.preferred_language is Language.AR
    assert customer.payment_terms_days == 30  # month-end rule: 0 + 30 days
    (contact,) = customer.contacts
    assert contact.email == "hana.alblooshi@example.ae"  # stored lower-case
    assert contact.title is None and contact.phone is None  # Odoo's false → None
