"""Odoo → our DTOs for the cases the demo data never has: money registered but not yet
reconciled (`in_payment`), a reversed (credited) and a cancelled invoice, 5 % VAT lines,
capital letters in an e-mail, a month-end payment term; P2-18: the company's own e-mail as a
contact (deduplicated with a child's). A fake Odoo answers by URL."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

import httpx2
import pytest

from cashflow.connectors.base import ContactDTO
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
    "email": False,
}


def _odoo(request: httpx2.Request, partner: dict[str, Any] = PARTNER) -> httpx2.Response:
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
            return httpx2.Response(200, json=[partner])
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


def _connector(**partner: Any) -> OdooConnector:
    record = {**PARTNER, **partner}
    transport = httpx2.MockTransport(lambda request: _odoo(request, record))
    return OdooConnector(OdooClient("http://odoo.test", "db", "k", transport=transport))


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


# ------------------------------------------------------------------ P2-18: the company's e-mail
async def _contacts(**partner: Any) -> tuple[ContactDTO, ...]:
    erp = _connector(**partner)
    (customer,) = [c async for c in erp.fetch_customers(None)]
    await erp.aclose()
    return customer.contacts


async def test_the_company_email_alone_becomes_a_contact() -> None:
    """The live case (22 Dec): a new company with its address on the company record and no
    child contact. Its address is a contact (lower-cased, trimmed), named after the company."""
    contacts = await _contacts(child_ids=[], email=" Accounts@AlNoor-Medical.Example.com ")
    assert contacts == (
        ContactDTO("7", "Al Noor Medical", "accounts@alnoor-medical.example.com", None, None),
    )


async def test_the_company_email_comes_after_the_children() -> None:
    contacts = await _contacts(email="accounts@alnoor-medical.example.com")
    assert [(c.erp_id, c.email) for c in contacts] == [
        ("70", "hana.alblooshi@example.ae"),
        ("7", "accounts@alnoor-medical.example.com"),
    ]


async def test_one_contact_per_address_the_child_wins() -> None:
    """The company's e-mail is a child's address (any case): one contact, the child's."""
    (contact,) = await _contacts(email="HANA.AlBlooshi@example.ae")
    assert (contact.erp_id, contact.name, contact.email) == (
        "70",
        "Hana",
        "hana.alblooshi@example.ae",
    )


@pytest.mark.parametrize("empty", [False, "", "   "])
async def test_no_company_email_no_extra_contact(empty: Any) -> None:
    assert [c.erp_id for c in await _contacts(email=empty)] == ["70"]
    assert await _contacts(child_ids=[], email=empty) == ()


async def test_the_company_email_is_read() -> None:
    """`email` is in the fields the customer read asks for (else Odoo would not send it)."""
    asked: list[list[str]] = []

    def spy(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("res.partner/search_read") and body["domain"][0][2] == [7]:
            asked.append(body["fields"])
        return _odoo(request)

    erp = OdooConnector(
        OdooClient("http://odoo.test", "db", "k", transport=httpx2.MockTransport(spy))
    )
    _ = [c async for c in erp.fetch_customers(None)]
    await erp.aclose()
    assert asked and "email" in asked[0]


# ------------------------------------------------------------------ P2-18: contacts changed alone
class Partners:
    """A small `res.partner` table behind the JSON-2 calls the customer read makes, with the
    domain operators it uses (`=`, `!=`, `>`, `>=`, `in`) and its `write_date, id` order."""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}

    def company(self, i: int, name: str, written: str) -> None:
        self.rows[i] = {
            **PARTNER,
            "id": i,
            "name": name,
            "vat": False,
            "property_payment_term_id": False,
            "is_company": True,
            "customer_rank": 1,
            "type": "contact",
            "commercial_partner_id": [i, name],
            "write_date": written,
            "child_ids": [],
        }

    def contact(self, i: int, company: int, email: str, written: str) -> None:
        self.rows[i] = {
            "id": i,
            "name": f"Contact {i}",
            "email": email,
            "function": False,
            "phone": False,
            "is_company": False,
            "customer_rank": 0,
            "type": "contact",
            "parent_id": [company, "x"],
            "commercial_partner_id": [company, "x"],
            "write_date": written,
        }
        self.rows[company]["child_ids"] = sorted({*self.rows[company]["child_ids"], i})

    @staticmethod
    def _match(row: dict[str, Any], domain: list[Any]) -> bool:
        for field, op, value in domain:
            have = row.get(field, False)
            if isinstance(have, list):  # a many2one: [id, name]
                have = have[0]
            if op == "=":
                ok = have == value
            elif op == "!=":
                ok = have != value
            elif op == ">":
                ok = have > value
            elif op == ">=":
                ok = have >= value
            else:
                assert op == "in"
                ok = have in value
            if not ok:
                return False
        return True

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        found = [r for r in self.rows.values() if self._match(r, body["domain"])]
        if body.get("order"):
            found.sort(key=lambda r: (r["write_date"], r["id"]))
        path = request.url.path.removeprefix("/json/2/")
        if path == "res.partner/search":
            return httpx2.Response(200, json=[r["id"] for r in found])
        if path == "res.partner/search_read":
            fields = body["fields"]
            return httpx2.Response(
                200, json=[{"id": r["id"]} | {f: r.get(f, False) for f in fields} for r in found]
            )
        return httpx2.Response(404, json={"name": "werkzeug.NotFound"})

    async def read(self, since: dt.datetime | None) -> list[Any]:
        transport = httpx2.MockTransport(self.handle)
        erp = OdooConnector(OdooClient("http://odoo.test", "db", "k", transport=transport))
        out = [c async for c in erp.fetch_customers(since)]
        await erp.aclose()
        return out


SYNCED = dt.datetime(2026, 12, 22, 9, 0, tzinfo=dt.UTC)  # the last sync's cursor


def _two_companies() -> Partners:
    odoo = Partners()
    odoo.company(7, "Al Noor Medical", "2026-12-01 08:00:00")
    odoo.company(8, "Gulf Retail", "2026-12-01 08:00:00")
    return odoo


async def test_a_contact_created_alone_brings_its_company_into_the_next_read() -> None:
    """The live case: a contact created in Odoo after the last sync on its own (the company
    record is not written). The incremental read still returns the company, with the new
    contact, dated by the contact's change (so the cursor moves on, never back)."""
    odoo = _two_companies()
    assert await odoo.read(SYNCED) == []  # nothing changed since
    odoo.contact(70, 7, "Accounts@AlNoor-Medical.example.com", "2026-12-22 10:15:00")
    (customer,) = await odoo.read(SYNCED)
    assert customer.erp_id == "7"
    assert [c.email for c in customer.contacts] == ["accounts@alnoor-medical.example.com"]
    assert customer.updated_at == dt.datetime(2026, 12, 22, 10, 15, tzinfo=dt.UTC)


async def test_a_company_and_its_contact_both_changed_come_once_in_change_order() -> None:
    odoo = _two_companies()
    odoo.contact(70, 7, "hana@example.com", "2026-12-22 09:30:00")
    odoo.rows[7]["write_date"] = "2026-12-22 09:10:00"  # the company edited too
    odoo.rows[8]["write_date"] = "2026-12-22 09:20:00"
    rows = await odoo.read(SYNCED)
    assert [(c.erp_id, c.updated_at.minute) for c in rows] == [("8", 20), ("7", 30)]


async def test_a_contact_of_a_company_that_is_not_a_customer_brings_nothing() -> None:
    odoo = _two_companies()
    odoo.company(9, "A supplier", "2026-12-01 08:00:00")
    odoo.rows[9]["customer_rank"] = 0
    odoo.contact(90, 9, "sales@supplier.example.com", "2026-12-22 10:00:00")
    assert await odoo.read(SYNCED) == []


async def test_the_first_sync_reads_every_customer_as_before() -> None:
    odoo = _two_companies()
    odoo.contact(70, 7, "hana@example.com", "2026-12-22 10:15:00")
    rows = await odoo.read(None)
    assert [c.erp_id for c in rows] == ["7", "8"]
    assert rows[0].updated_at == dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC)  # its own date
