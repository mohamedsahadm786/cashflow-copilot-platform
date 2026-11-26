"""Past disputes: the closed cases `find_similar_cases` searches (phase 3.4).

    await load_past_disputes(session, tenant_id, corpus_past_disputes())

The demo seller's 25 past disputes live in `corpus/disputes/disputes.json` (made in 0.4, not
regenerated). Each becomes one `disputes` row: the customer found by its name (as the seed
finds it to add the aliases: the ERP's ids differ by connector), the invoice by its number
(none if the tenant doesn't have it), the claim and outcome as the corpus wrote them, and the
analyst's notes. A rejected claim (`no_action`) is `closed_no_action`, every other one
`resolved` (BLUEPRINT 6: the corpus says `resolved` for all 25).

Safe to run twice: a ref (`D-001`) the tenant already has is left alone. The rows are not
searchable until they are indexed (`make embed-backfill`, `cashflow.search.index`).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.config import REPO_ROOT
from cashflow.db.enums import DisputeClaimType, DisputeOutcome, DisputeStatus
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.search import Dispute

CORPUS = REPO_ROOT / "corpus"


@dataclass(frozen=True, slots=True)
class PastDispute:
    ref: str
    customer_name: str
    invoice_number: str | None
    claim_type: DisputeClaimType
    claimed_amount: Decimal
    outcome: DisputeOutcome
    resolved_amount: Decimal
    opened_on: dt.date
    resolved_on: dt.date
    notes: str


def corpus_past_disputes() -> list[PastDispute]:
    rows: list[dict[str, Any]] = json.loads(
        (CORPUS / "disputes" / "disputes.json").read_text(encoding="utf-8")
    )
    return [
        PastDispute(
            ref=r["id"],
            customer_name=r["customer_name"],
            invoice_number=r.get("invoice_ref"),
            claim_type=DisputeClaimType(r["dispute_type"]),
            claimed_amount=Decimal(str(r["amount_disputed_aed"])).quantize(Decimal("0.01")),
            outcome=DisputeOutcome(r["resolution_type"]),
            resolved_amount=Decimal(str(r["resolution_amount_aed"])).quantize(Decimal("0.01")),
            opened_on=dt.date.fromisoformat(r["detected_at"]),
            resolved_on=dt.date.fromisoformat(r["resolved_at"]),
            notes=r["resolution_notes"],
        )
        for r in rows
    ]


def status_for(outcome: DisputeOutcome) -> DisputeStatus:
    return (
        DisputeStatus.CLOSED_NO_ACTION
        if outcome is DisputeOutcome.NO_ACTION
        else DisputeStatus.RESOLVED
    )


async def load_past_disputes(
    session: AsyncSession, tenant_id: uuid.UUID, disputes: list[PastDispute]
) -> int:
    """Insert the ones the tenant doesn't have yet; returns how many were added. Inside the
    caller's tenant transaction (RLS). A customer the tenant doesn't have is an error: the
    ERP sync runs first."""
    names = await session.execute(select(Customer.name, Customer.id))
    customers: dict[str, uuid.UUID] = {r.name: r.id for r in names}
    numbers = [d.invoice_number for d in disputes if d.invoice_number]
    found = await session.execute(
        select(Invoice.number, Invoice.id).where(Invoice.number.in_(numbers))
    )
    invoices: dict[str, uuid.UUID] = {r.number: r.id for r in found}
    missing = sorted({d.customer_name for d in disputes} - set(customers))
    if missing:
        raise LookupError(f"customers not synced yet: {missing}")
    added = 0
    for d in disputes:
        inserted = await session.execute(
            insert(Dispute)
            .values(
                tenant_id=tenant_id,
                ref=d.ref,
                customer_id=customers[d.customer_name],
                invoice_id=invoices.get(d.invoice_number) if d.invoice_number else None,
                claim_type=d.claim_type,
                claimed_amount=d.claimed_amount,
                status=status_for(d.outcome),
                outcome=d.outcome,
                resolved_amount=d.resolved_amount,
                opened_on=d.opened_on,
                resolved_on=d.resolved_on,
                notes=d.notes,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "ref"])
            .returning(Dispute.id)
        )
        added += inserted.scalar_one_or_none() is not None
    return added
