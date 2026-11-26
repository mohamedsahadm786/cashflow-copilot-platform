"""What the dispute agent is shown about one dispute: `DisputeCase` (phase 3.6, ADR-008 layer 3).

    case = await load_case(session, dispute_id)     # inside the tenant's transaction (RLS)
    case.prompt_view()                               # the agent's whole input, as a dict

**Validated fields only.** The case is built in code from:
- the dispute row (our own record): its number, claim type, claimed amount (or none), the
  date it was opened (the customer's notice), the invoice it is about, and the delivery
  date when our own delivery record has one;
- the source email's facts **through `mail.extract.agent_view`** (valid facts only, never
  `quoted_text`), so `EmailFactsForAgents` is the only trace of the email; and the email's
  attachments **counted by type** (images, PDFs, other): their names are the sender's
  words, so they are not shown, and nobody has opened the files;
- the customer's name from `customers` (master data, not the email);
- the tenant's credit-note approval limits;
- the day counts between delivery and notice, computed here: calendar days and **business
  days as the MSAs define them** ("any day other than Friday, Saturday, or a UAE public
  holiday", MSA §2). Public holidays are not modelled (said plainly: a window that spans
  one counts it as a business day).

**No database id reaches the model**, nor the dispute's own number (`D-2026-0001`): it says
nothing about the claim, and it depends on the order in which concurrent triages opened
their disputes, so a recording would not replay. The invoice is its number. Ids stay in
`DisputeCase` for the tools, which fix the customer and invoice in code.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.enums import ActionType, DisputeClaimType, DisputeStatus
from cashflow.db.models.access import ApprovalLimit
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute
from cashflow.llm.schemas import EmailFactsForAgents
from cashflow.mail.extract import agent_view

# Friday and Saturday (date.weekday(): Monday = 0): not business days under the MSAs.
WEEKEND = frozenset({4, 5})


def business_days_between(start: dt.date, end: dt.date) -> int:
    """Business days after `start` up to and including `end` (the MSAs' "within N Business
    Days of the delivery date"): the delivery day itself is day 0."""
    if end <= start:
        return 0
    days = (end - start).days
    return sum((start + dt.timedelta(days=n)).weekday() not in WEEKEND for n in range(1, days + 1))


def attachment_counts(attachments: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Images / PDFs / other, by the content type the mail parser stored. Names are left out
    (the sender wrote them); the files were never opened."""
    counts = {"images": 0, "pdf_documents": 0, "other": 0}
    for a in attachments:
        kind = str(a.get("content_type", "")).lower()
        if kind.startswith("image/"):
            counts["images"] += 1
        elif kind == "application/pdf":
            counts["pdf_documents"] += 1
        else:
            counts["other"] += 1
    return counts


def _iso(day: dt.date | None) -> str | None:
    return None if day is None else day.isoformat()


@dataclass(frozen=True, slots=True)
class CreditLimit:
    role: str
    max_amount: Decimal | None


@dataclass(frozen=True, slots=True)
class DisputeCase:
    dispute_id: uuid.UUID
    ref: str
    status: DisputeStatus
    customer_id: uuid.UUID
    customer_name: str
    claim_type: DisputeClaimType
    claimed_amount: Decimal | None
    opened_on: dt.date
    delivered_on: dt.date | None
    invoice_id: uuid.UUID | None
    invoice_number: str | None
    invoice_open_amount: Decimal | None
    facts: EmailFactsForAgents | None
    attachments: dict[str, int]
    credit_limits: tuple[CreditLimit, ...]  # smallest first

    @property
    def highest_limit(self) -> Decimal | None:
        amounts = [c.max_amount for c in self.credit_limits if c.max_amount is not None]
        return max(amounts) if amounts else None

    def prompt_view(self) -> dict[str, Any]:
        """The agent's input: words, numbers, dates. Never an id, never email text."""
        days: dict[str, int | None] = {"calendar": None, "business": None}
        if self.delivered_on is not None:
            days = {
                "calendar": (self.opened_on - self.delivered_on).days,
                "business": business_days_between(self.delivered_on, self.opened_on),
            }
        return {
            "dispute": {
                "claim_type": self.claim_type.value,
                "claimed_amount": None if self.claimed_amount is None else str(self.claimed_amount),
                "currency": "AED",
                "notified_on": self.opened_on.isoformat(),
                "invoice_number": self.invoice_number,
                "delivered_on": None
                if self.delivered_on is None
                else self.delivered_on.isoformat(),
                "days_from_delivery_to_notice": days,
            },
            "customer": {"name": self.customer_name},
            "email_facts": None if self.facts is None else self.facts.model_dump(mode="json"),
            "attachments": self.attachments,
            "credit_note_approval_limits": [
                {
                    "role": c.role,
                    "max_amount": None if c.max_amount is None else str(c.max_amount),
                }
                for c in self.credit_limits
            ],
        }


async def credit_limits(session: AsyncSession) -> tuple[CreditLimit, ...]:
    rows = await session.execute(
        select(ApprovalLimit.role, ApprovalLimit.max_amount)
        .where(ApprovalLimit.action_type == ActionType.CREDIT_NOTE)
        .order_by(ApprovalLimit.max_amount.asc().nulls_last())
    )
    return tuple(CreditLimit(r.role.value, r.max_amount) for r in rows)


async def load_case(session: AsyncSession, dispute_id: uuid.UUID) -> DisputeCase | None:
    """The case of one dispute, read in the caller's tenant transaction (RLS scopes it)."""
    d = await session.get(Dispute, dispute_id)
    if d is None:
        return None
    customer_name = await session.scalar(select(Customer.name).where(Customer.id == d.customer_id))
    invoice = await session.get(Invoice, d.invoice_id) if d.invoice_id is not None else None
    facts: EmailFactsForAgents | None = None
    attachments: dict[str, int] = attachment_counts([])
    if d.source_email_id is not None:
        row = (
            await session.execute(
                select(ExtractedEmailFacts.facts, ExtractedEmailFacts.is_valid).where(
                    ExtractedEmailFacts.email_id == d.source_email_id
                )
            )
        ).one_or_none()
        if row is not None:
            facts = agent_view(row.facts, row.is_valid)  # the agent-view rule (3.3)
        files = await session.scalar(
            select(EmailMessage.attachments).where(EmailMessage.id == d.source_email_id)
        )
        attachments = attachment_counts(files or [])
    return DisputeCase(
        dispute_id=d.id,
        ref=d.ref,
        status=d.status,
        customer_id=d.customer_id,
        customer_name=customer_name or "",
        claim_type=d.claim_type,
        claimed_amount=d.claimed_amount,
        opened_on=d.opened_on,
        delivered_on=d.delivered_on,
        invoice_id=d.invoice_id,
        invoice_number=invoice.number if invoice is not None else None,
        invoice_open_amount=invoice.open_amount if invoice is not None else None,
        facts=facts,
        attachments=attachments,
        credit_limits=await credit_limits(session),
    )
