"""The ERP connector contract (docs/BLUEPRINT.md section 15): one suite, every connector.

Runs against the in-memory fake always, and against the real Odoo 19 when it is running
(`make erp-up`, then `make test-odoo`). The real run uses the separate database
`rimalcrest_test` (`make odoo-init-test`), because the payment tests write to it.

Assertions are about what must hold for *any* ERP with the demo corpus, not about one
snapshot: the Odoo test database keeps the small payments earlier runs made.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import (
    CreditNoteDTO,
    CustomerDTO,
    ErpConnector,
    InvoiceDTO,
    PaymentDTO,
    PermanentConnectorError,
    TransientConnectorError,
)
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.odoo import OdooConnector
from cashflow.connectors.odoo.client import OdooClient
from cashflow.db.enums import InvoiceStatus, Language

CORPUS = REPO_ROOT / "corpus"
MASTER = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
INVOICES = {
    i["invoice_number"]: i
    for i in json.loads((CORPUS / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8"))
}
PAID_IN_CORPUS = {n for n, i in INVOICES.items() if i["status_label"] == "paid"}


def _env(key: str) -> str:
    text = (REPO_ROOT / ".env").read_text(encoding="utf-8") if (REPO_ROOT / ".env").exists() else ""
    m = re.search(rf"^{key}=(.*)$", text, re.MULTILINE)
    return m.group(1).strip() if m else ""


ODOO_URL = _env("ODOO_URL") or "http://localhost:8069"
ODOO_KEY = _env("ODOO_TEST_API_KEY")
ODOO_DB = "rimalcrest_test"


def _odoo(page_size: int = 200) -> OdooConnector:
    return OdooConnector(OdooClient(ODOO_URL, ODOO_DB, ODOO_KEY), page_size=page_size)


@pytest.fixture(
    params=[
        "fake",
        pytest.param(
            "odoo",
            marks=[
                pytest.mark.odoo,
                pytest.mark.skipif(
                    not ODOO_KEY, reason="no ODOO_TEST_API_KEY (make odoo-init-test)"
                ),
            ],
        ),
    ]
)
async def erp(request: pytest.FixtureRequest) -> AsyncIterator[ErpConnector]:
    connector: Any = FakeErpConnector() if request.param == "fake" else _odoo()
    yield connector
    await connector.aclose()


async def _customers(erp: ErpConnector, since: dt.datetime | None = None) -> list[CustomerDTO]:
    return [c async for c in erp.fetch_customers(since)]


async def _invoices(erp: ErpConnector, since: dt.datetime | None = None) -> list[InvoiceDTO]:
    return [i async for i in erp.fetch_invoices(since)]


def _corpus_invoices(rows: list[InvoiceDTO]) -> list[InvoiceDTO]:
    return [r for r in rows if r.number in INVOICES]


# ================================================================== reading
async def test_check(erp: ErpConnector) -> None:
    result = await erp.check()
    assert result.ok and result.detail


async def test_customers_match_the_corpus(erp: ErpConnector) -> None:
    customers = {c.name: c for c in await _customers(erp)}
    for expected in MASTER["customers"]:
        got = customers[expected["name"]]
        assert got.trn == expected["trn"]
        assert got.payment_terms_days == expected["payment_terms_days"]
        assert got.preferred_language is Language(expected["preferred_language"])
        assert got.updated_at.tzinfo is dt.UTC
    emails = {c.email for cust in customers.values() for c in cust.contacts}
    assert {p["email"].lower() for p in MASTER["contacts"]} <= emails
    assert all(e == e.lower() for e in emails if e)


async def test_invoices_match_the_corpus(erp: ErpConnector) -> None:
    rows = _corpus_invoices(await _invoices(erp))
    assert {r.number for r in rows} == set(INVOICES)
    customer_names = {c.erp_id: c.name for c in await _customers(erp)}
    for r in rows:
        corpus = INVOICES[r.number]
        assert r.total_amount == Decimal(str(corpus["amount_aed"])).quantize(Decimal("0.01"))
        assert customer_names[r.customer_erp_id] == corpus["customer_name"]
        assert (r.issue_date.isoformat(), r.due_date.isoformat()) == (
            corpus["issued_date"],
            corpus["due_date"],
        )
        assert r.currency == "AED"
        # The lines add up to the invoice (no VAT in the corpus).
        assert sum(line.line_total for line in r.lines) == r.total_amount
        assert [line.line_no for line in r.lines] == list(range(1, len(r.lines) + 1))
        assert all(line.vat_rate == 0 for line in r.lines)


async def test_status_and_open_amount_always_agree(erp: ErpConnector) -> None:
    for r in await _invoices(erp):
        assert Decimal(0) <= r.open_amount <= r.total_amount, r.number
        if r.status is InvoiceStatus.PAID:
            assert r.open_amount == 0, r.number
        elif r.status is InvoiceStatus.OPEN:
            assert r.open_amount == r.total_amount, r.number
        elif r.status is InvoiceStatus.PARTIALLY_PAID:
            assert 0 < r.open_amount < r.total_amount, r.number
        if r.number in PAID_IN_CORPUS:
            assert r.status is InvoiceStatus.PAID, r.number


async def test_reads_are_oldest_first_and_at_or_after_since(erp: ErpConnector) -> None:
    rows = await _invoices(erp)
    times = [r.updated_at for r in rows]
    assert times == sorted(times)
    newest = times[-1]
    again = await _invoices(erp, since=newest)
    assert again and all(r.updated_at >= newest for r in again)  # "at or after": no gap
    assert await _invoices(erp, since=newest + dt.timedelta(days=1)) == []


@pytest.mark.odoo
@pytest.mark.skipif(not ODOO_KEY, reason="no ODOO_TEST_API_KEY (make odoo-init-test)")
async def test_small_pages_give_the_same_records() -> None:
    small, big = _odoo(page_size=7), _odoo()
    try:
        a = [i.erp_id for i in await _invoices(small)]
        b = [i.erp_id for i in await _invoices(big)]
    finally:
        await small.aclose()
        await big.aclose()
    assert a == b and len(a) == len(set(a))


# ================================================================== writing
async def test_payment_is_idempotent_by_ref(erp: ErpConnector) -> None:
    before = await _invoices(erp)
    target = max(
        (r for r in before if r.status is InvoiceStatus.OPEN and r.number in INVOICES),
        key=lambda r: r.total_amount,
    )
    cursor = max(r.updated_at for r in before)
    ref = f"test-{uuid.uuid4()}"
    payment = PaymentDTO(target.erp_id, Decimal("1.00"), dt.date(2026, 11, 10), "contract test")

    first = await erp.register_payment(payment, ref)
    again = await erp.register_payment(payment, ref)
    assert first.created and not again.created and again.erp_id == first.erp_id

    changed = {r.erp_id: r for r in await _invoices(erp, since=cursor)}
    after = changed[target.erp_id]  # the sync will see it
    assert after.status is InvoiceStatus.PARTIALLY_PAID
    assert after.open_amount == target.open_amount - Decimal("1.00")  # paid once, not twice


async def test_overpayment_and_closed_invoices_are_refused(erp: ErpConnector) -> None:
    rows = await _invoices(erp)
    open_one = next(r for r in rows if r.status is InvoiceStatus.OPEN and r.number in INVOICES)
    paid_one = next(r for r in rows if r.status is InvoiceStatus.PAID)
    too_much = PaymentDTO(open_one.erp_id, open_one.open_amount + 1, dt.date(2026, 11, 10), "x")
    with pytest.raises(PermanentConnectorError):
        await erp.register_payment(too_much, f"test-{uuid.uuid4()}")
    paid = PaymentDTO(paid_one.erp_id, Decimal("1.00"), dt.date(2026, 11, 10), "x")
    with pytest.raises(PermanentConnectorError):
        await erp.register_payment(paid, f"test-{uuid.uuid4()}")


# ================================================================== credit notes (3.7)
async def _open_target(erp: ErpConnector) -> tuple[InvoiceDTO, dt.datetime]:
    rows = await _invoices(erp)
    target = max(
        (r for r in rows if r.status is InvoiceStatus.OPEN and r.number in INVOICES),
        key=lambda r: r.total_amount,
    )
    return target, max(r.updated_at for r in rows)


async def test_credit_note_is_idempotent_by_ref(erp: ErpConnector) -> None:
    """The live-Odoo run of this test (marker `odoo`) has not been run yet: it needs
    `make erp-up` + `make odoo-init-test` (Odoo's RAM), planned with the M4 demo."""
    target, cursor = await _open_target(erp)
    ref = f"D-TEST-{uuid.uuid4().hex[:8]}"
    credit = CreditNoteDTO(target.erp_id, Decimal("1.00"), f"Contract test: dispute {ref}")

    first = await erp.create_credit_note(credit, ref)
    again = await erp.create_credit_note(credit, ref)  # a retry after a lost answer
    assert first.created and not again.created and again.erp_id == first.erp_id
    assert first.number and again.number == first.number

    after = {r.erp_id: r for r in await _invoices(erp, since=cursor)}[target.erp_id]
    assert after.open_amount == target.open_amount - Decimal("1.00")  # credited once
    assert after.status is InvoiceStatus.PARTIALLY_PAID


async def test_overcredit_and_closed_invoices_are_refused(erp: ErpConnector) -> None:
    rows = await _invoices(erp)
    open_one = next(r for r in rows if r.status is InvoiceStatus.OPEN and r.number in INVOICES)
    paid_one = next(r for r in rows if r.status is InvoiceStatus.PAID)
    too_much = CreditNoteDTO(open_one.erp_id, open_one.open_amount + 1, "x")
    with pytest.raises(PermanentConnectorError):
        await erp.create_credit_note(too_much, f"D-TEST-{uuid.uuid4().hex[:8]}")
    paid = CreditNoteDTO(paid_one.erp_id, Decimal("1.00"), "x")
    with pytest.raises(PermanentConnectorError):
        await erp.create_credit_note(paid, f"D-TEST-{uuid.uuid4().hex[:8]}")
    unchanged = {r.erp_id: r for r in await _invoices(erp)}[open_one.erp_id]
    assert unchanged.open_amount == open_one.open_amount  # a refusal writes nothing


# ================================================================== errors (real Odoo)
@pytest.mark.odoo
@pytest.mark.skipif(not ODOO_KEY, reason="no ODOO_TEST_API_KEY (make odoo-init-test)")
async def test_wrong_key_is_permanent() -> None:
    bad = OdooConnector(OdooClient(ODOO_URL, ODOO_DB, "not-a-key"))
    try:
        with pytest.raises(PermanentConnectorError, match="401"):
            await bad.check()
    finally:
        await bad.aclose()


async def test_unreachable_odoo_is_transient(tmp_path: Path) -> None:
    down = OdooConnector(OdooClient("http://127.0.0.1:9", ODOO_DB, "k"))
    try:
        with pytest.raises(TransientConnectorError):
            await down.check()
    finally:
        await down.aclose()
