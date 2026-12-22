"""How an invoice was settled: paid, credited, open (P1-11, found live 22 Dec 2026).

`invoices.status` is the lifecycle status that matching, collections and the ERP sync run
on, and it can't tell a payment from a credit: a dispute resolved with a partial credit note
leaves the invoice `partially_paid` (`cashflow.disputes.credit.resolve`), and so does Odoo's
`payment_state = partial`. An assistant then read "partially paid, AED 264 settled" for an
invoice nobody had paid. The stored status stays as it is; this module adds the breakdown,
computed from our `credit_notes`:

| Invoice | total | open | credited | → paid | settlement status |
|---|---|---|---|---|---|
| INV-2026-0001 (live example) | 660.00 | 396.00 | 264.00 | 0.00 | partially_credited |
| part paid, part credited | 1,000.00 | 300.00 | 200.00 | 500.00 | partially_paid_and_credited |
| fully settled, both | 1,000.00 | 0.00 | 200.00 | 800.00 | paid_and_credited |
| fully credited | 1,000.00 | 0.00 | 1,000.00 | 0.00 | credited |
| no credit note | any | any | 0.00 | total - open | the stored status |

`paid = max(total - open - credited, 0.00)`; a cancelled invoice stays `cancelled`.

**The honest limit:** only credit notes made through our dispute flow are in `credit_notes`.
A credit note someone makes directly in the ERP lowers the invoice's open amount through
the sync but is not a row here, so it still shows as **paid**.

**Counted only once applied.** A credit note counts as credited only when its dispute is
`resolved`: that is the moment `resolve()` lowers the invoice's open amount. Between the
ERP creating the note and the resolve (or when its e-invoice is rejected, which stops the
resolve), the open amount is still the full amount, and counting the note then would make
credited + open larger than the total.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.enums import CreditNoteStatus, DisputeStatus, InvoiceStatus
from cashflow.db.models.actions import CreditNote
from cashflow.db.models.search import Dispute

# The credit notes that exist in the ERP: every status but `requested` (not created yet) and
# `cancelled` (the ERP refused; nothing there): the `erp_id_iff_created` constraint.
CREDITED_NOTE_STATUSES = frozenset(CreditNoteStatus) - {
    CreditNoteStatus.REQUESTED,
    CreditNoteStatus.CANCELLED,
}

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class CreditRef:
    """One credit note on an invoice."""

    number: str | None  # the ERP's document number (RINV/2026/00001); None until known
    amount: Decimal
    dispute: str | None  # the dispute's ref (D-2026-0001)


async def credits_by_invoice(
    s: AsyncSession, invoice_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[CreditRef]]:
    """Each invoice's credit notes that exist in the ERP and were applied to it (the dispute
    is resolved), oldest first: one query, in the caller's tenant session (RLS)."""
    out: dict[uuid.UUID, list[CreditRef]] = defaultdict(list)
    if not invoice_ids:
        return out
    rows = await s.execute(
        select(CreditNote.invoice_id, CreditNote.number, CreditNote.amount, Dispute.ref)
        .join(Dispute, Dispute.id == CreditNote.dispute_id)
        .where(
            CreditNote.invoice_id.in_(invoice_ids),
            CreditNote.status.in_(CREDITED_NOTE_STATUSES),
            Dispute.status == DisputeStatus.RESOLVED,
        )
        .order_by(CreditNote.created_at, CreditNote.id)
    )
    for invoice_id, number, amount, ref in rows:
        out[invoice_id].append(CreditRef(number=number or None, amount=amount, dispute=ref))
    return out


def credited_total(credits: Sequence[CreditRef]) -> Decimal:
    return sum((c.amount for c in credits), ZERO).quantize(CENT)


def settlement(
    total: Decimal, open_: Decimal, credited: Decimal, stored: InvoiceStatus
) -> tuple[Decimal, str]:
    """(paid, settlement status): see the table in the module docstring."""
    paid = max(total - open_ - credited, ZERO).quantize(CENT)
    if credited <= 0 or stored is InvoiceStatus.CANCELLED:
        return paid, stored.value
    if open_ > 0:
        return paid, "partially_paid_and_credited" if paid > 0 else "partially_credited"
    return paid, "paid_and_credited" if paid > 0 else "credited"
