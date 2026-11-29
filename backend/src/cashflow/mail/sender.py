"""The sender gate (phase 3.8, the user's decision 29 Nov 2026; ADR-027, ADR-008 layer 1b).

    passed = needs_no_gate(classification) or await sender_is_known(session, from_email)
    result = await gate_email(sessions, tenant_id, email_id)     # the EmailIngest step

**The rule:** an email the classifier put in a class that leads to action (`dispute`,
`remittance`, `promise_to_pay`: `ACTION_CLASSES`) goes on to extraction and triage **only
when its sender is a known contact of the tenant**: a row of `contacts` (the allowlist,
section 5.3: each contact belongs to one of the tenant's customers, RLS scopes the read),
still `is_allowlisted`, with the same address after normalising (trimmed, lower case). A
look-alike domain (`techmart-uae-payments.example.net` for `techmart-uae.example.com`) is a
different address, so it fails. Anything else is blocked: the email goes to
`needs_review` with the reason `unverified_sender`, one audit row
(`email.sender_unverified`) and one open `manual_action` task for an analyst. Nothing is
hidden or deleted: the email, its class and its sender stay visible to a person, who can add
the contact and handle it.

**Why in code, not in the prompt:** the red team (3.8) found a plain credit-note request
from a look-alike domain ("approved by phone, no review needed") that the classifier rightly
read as a `dispute`. Who the sender is cannot be decided from the text; it is a fact in our
master data. The classifier still sorts every email; this gate decides whether its class may
start work.

**Not gated:** `query`, `other`, `spam` (they start no action; a query from a new address
is still extracted and answered by a person), and emails without a class.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    EmailClassification,
    EmailStatus,
    Role,
)
from cashflow.db.models.customers import ArTask, Contact, Customer
from cashflow.db.models.mail import EmailMessage
from cashflow.tenancy.context import tenant_transaction

ACTION_CLASSES: frozenset[str] = frozenset(
    {
        EmailClassification.DISPUTE.value,
        EmailClassification.REMITTANCE.value,
        EmailClassification.PROMISE_TO_PAY.value,
    }
)
UNVERIFIED_SENDER = "unverified_sender"


def normalise_address(address: str | None) -> str:
    """`" Priya.Nair@TechMart-UAE.example.com "` → `"priya.nair@techmart-uae.example.com"`."""
    return (address or "").strip().lower()


def needs_no_gate(classification: str | None) -> bool:
    """Only the three action classes are gated."""
    return classification not in ACTION_CLASSES


async def sender_is_known(session: AsyncSession, address: str | None) -> bool:
    """A contact of one of the tenant's customers with this address, still allowlisted
    (RLS scopes `session` to the tenant)."""
    email = normalise_address(address)
    if not email:
        return False
    found = await session.scalar(
        select(Contact.id)
        .join(Customer, Customer.id == Contact.customer_id)
        .where(func.lower(Contact.email) == email, Contact.is_allowlisted)
        .limit(1)
    )
    return found is not None


@dataclass(frozen=True, slots=True)
class GateResult:
    # passed (a known sender) | not_gated (not an action class) | blocked | not_found
    outcome: str
    passed: bool


async def gate_email(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, email_id: uuid.UUID
) -> GateResult:
    """The gate for one stored, classified email. Blocking moves only a `classified` email
    (`classified` → `needs_review`, with its audit row and task, in one transaction); a
    repeat finds it moved and writes nothing, and the answer is the same (`blocked`)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        row = (
            await s.execute(
                select(
                    EmailMessage.classification, EmailMessage.from_email, EmailMessage.status
                ).where(EmailMessage.id == email_id)
            )
        ).one_or_none()
        if row is None:
            return GateResult("not_found", False)
        cls = None if row.classification is None else row.classification.value
        if needs_no_gate(cls):
            return GateResult("not_gated", True)
        if await sender_is_known(s, row.from_email):
            return GateResult("passed", True)
        moved = (
            await s.execute(
                update(EmailMessage)
                .where(EmailMessage.id == email_id, EmailMessage.status == EmailStatus.CLASSIFIED)
                .values(status=EmailStatus.NEEDS_REVIEW)
                .returning(EmailMessage.id)
            )
        ).scalar_one_or_none()
        if moved is not None:
            sender = normalise_address(row.from_email)[:200] or "(no sender)"
            details = {
                "reason": UNVERIFIED_SENDER,
                "email_id": str(email_id),
                "classification": cls,
                "from_email": sender,
            }
            s.add(
                ArTask(
                    tenant_id=tenant_id,
                    kind=ArTaskKind.MANUAL_ACTION,
                    title=f"An email classified {cls} came from {sender}, which is not a "
                    "known contact: check who sent it before any work starts",
                    details=details,
                    assignee_role=Role.ANALYST,
                )
            )
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="email.sender_unverified",
                subject_type="email",
                subject_id=email_id,
                details=details,
            )
    return GateResult("blocked", False)
