"""The settlement breakdown (P1-11): a credit note is never reported as a payment."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cashflow.db.enums import CreditNoteStatus, InvoiceStatus
from cashflow.invoices.settlement import (
    CREDITED_NOTE_STATUSES,
    CreditRef,
    credited_total,
    settlement,
)

D = Decimal


def test_live_example_partial_credit_nothing_paid() -> None:
    # INV-2026-0001, 22 Dec: AED 660.00, credit note AED 264.00, AED 396.00 open.
    # resolve() stored partially_paid; nobody paid anything.
    paid, status = settlement(D("660.00"), D("396.00"), D("264.00"), InvoiceStatus.PARTIALLY_PAID)
    assert paid == D("0.00")
    assert status == "partially_credited"


@pytest.mark.parametrize(
    ("total", "open_", "credited", "stored", "paid", "status"),
    [
        ("1000.00", "300.00", "200.00", InvoiceStatus.PARTIALLY_PAID, "500.00",
         "partially_paid_and_credited"),
        ("1000.00", "0.00", "200.00", InvoiceStatus.PAID, "800.00", "paid_and_credited"),
        ("1000.00", "0.00", "1000.00", InvoiceStatus.CREDITED, "0.00", "credited"),
        ("1000.00", "0.00", "1000.00", InvoiceStatus.PAID, "0.00", "credited"),
    ],
)  # fmt: skip
def test_rules_with_a_credit(
    total: str, open_: str, credited: str, stored: InvoiceStatus, paid: str, status: str
) -> None:
    assert settlement(D(total), D(open_), D(credited), stored) == (D(paid), status)


def test_over_credit_clamps_paid_at_zero() -> None:
    # More credited than total - open (e.g. the open amount not lowered yet): never negative.
    paid, status = settlement(D("660.00"), D("660.00"), D("264.00"), InvoiceStatus.OPEN)
    assert paid == D("0.00")
    assert status == "partially_credited"
    assert str(paid) == "0.00"


def test_cancelled_stays_cancelled() -> None:
    paid, status = settlement(D("660.00"), D("0.00"), D("264.00"), InvoiceStatus.CANCELLED)
    assert status == "cancelled"
    assert paid == D("396.00")


@pytest.mark.parametrize("stored", list(InvoiceStatus))
def test_no_credit_keeps_the_stored_status(stored: InvoiceStatus) -> None:
    paid, status = settlement(D("1000.00"), D("400.00"), D("0.00"), stored)
    assert status == stored.value
    assert paid == D("600.00")


def test_paid_is_quantized_to_cents() -> None:
    paid, _ = settlement(D("100"), D("33.3"), D("0"), InvoiceStatus.PARTIALLY_PAID)
    assert str(paid) == "66.70"


def test_credited_note_statuses_are_the_ones_in_the_erp() -> None:
    # Mirrors the erp_id_iff_created constraint: requested / cancelled have nothing there.
    assert {
        CreditNoteStatus.CREATED_IN_ERP,
        CreditNoteStatus.E_INVOICE_SUBMITTED,
        CreditNoteStatus.ACCEPTED,
        CreditNoteStatus.REJECTED,
    } == CREDITED_NOTE_STATUSES


def test_credited_total_sums_and_quantizes() -> None:
    refs = [CreditRef("RINV/2026/00001", D("264"), "D-2026-0001"), CreditRef(None, D("10.5"), None)]
    assert str(credited_total(refs)) == "274.50"
    assert str(credited_total([])) == "0.00"
