"""Opening a dispute from an email and storing the agent's recommendation (phase 3.6).

    opened = await open_dispute(sessions, tenant_id, email_id, dispute_id, workflow_id)
    stored = await recommend(sessions, gateway, tenant_id, dispute_id, workflow_id=...)

**`open_dispute`** (the `DisputeTriage` workflow's first step, `io`): idempotent per source
email. The dispute's id is derived from the email (`dispute_id_for`, uuid5: the workflow
computes it before the row exists, and the workflow id holds it), and `disputes` has
`UNIQUE (tenant_id, source_email_id)`. It opens a row only when:
- the email is classified `dispute` and its facts are **valid** (`agent_view`, 3.3); else
  nothing is opened and the email stays where it is, for a person;
- the customer is known **from our own records**: the customer of the tenant's invoices the
  facts name (one customer only), else the customer whose allowlisted contact sent it.
  Two customers, or none → nothing is opened (`customer_ambiguous` / `customer_unknown`).
Then one transaction: the row (status `investigating`, the next `D-YYYY-NNNN` number, the
claim type from the facts, `claimed_amount` = the largest amount in the facts that is not
a named invoice's total, or NULL; the first named invoice of that customer) + outbox
`ar.dispute.opened` + audit `dispute.opened`.

**`recommend`** (`llm`): a dispute that is not `investigating` is left alone (no model
call: an earlier run finished it). Else the agent runs (`cashflow.disputes.agent`) with a
fresh `run_id` for its evidence, outside any transaction; then one transaction moves it
`investigating → recommended` (conditional UPDATE: two runs at once store one) with the
recommendation, outbox `ar.dispute.recommended` and audit `dispute.recommended`. Nothing
is sent or credited: the recommendation waits for a person (3.7).

`escalate_unavailable` is the workflow's fallback when every attempt of `recommend` failed
(the provider stayed down): the same store, action `escalate`, reason `agent_unavailable`.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import ActorType, DisputeClaimType, DisputeStatus, EmailClassification
from cashflow.db.models.customers import Contact, Invoice
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute
from cashflow.disputes.agent import (
    DEFAULT_LIMITS,
    AgentOutcome,
    Limits,
    escalation,
    run_agent,
)
from cashflow.disputes.case import load_case
from cashflow.disputes.tools import SIMILAR_CASES_MODE, DisputeTools, SimilarMode
from cashflow.events.outbox import add_event
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.types import CallContext
from cashflow.mail.extract import agent_view
from cashflow.tenancy.context import tenant_transaction

# uuid5 namespace of dispute ids derived from their source email (a fixed random value).
DISPUTE_NAMESPACE = uuid.UUID("3b6f0d52-3c1e-4f7a-9d0e-6b1f3a5c3606")
UAE = dt.timezone(dt.timedelta(hours=4))  # Asia/Dubai: no daylight saving
CLAIM_TYPES = {
    "damaged_goods": DisputeClaimType.DAMAGED_GOODS,
    "pricing_error": DisputeClaimType.PRICING_ERROR,
    "quantity_mismatch": DisputeClaimType.QUANTITY_MISMATCH,
    "delivery_delay": DisputeClaimType.DELIVERY_DELAY,
    "other": DisputeClaimType.OTHER,
    "none": DisputeClaimType.OTHER,
}
_REF = re.compile(r"^D-(\d{4})-(\d{4})$")


def dispute_id_for(tenant_id: str, email_id: str) -> uuid.UUID:
    """The dispute an email opens: the same email, the same id, in any run (deterministic,
    so the workflow may compute it)."""
    return uuid.uuid5(DISPUTE_NAMESPACE, f"{tenant_id}:{email_id}")


@dataclass(frozen=True, slots=True)
class Opened:
    dispute_id: str
    outcome: str  # opened | unchanged | not_opened
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Recommended:
    dispute_id: str
    outcome: str  # recommended | unchanged
    action: str | None = None
    escalation_required: bool | None = None


def claimed_amount(amounts: list[Decimal], invoice_totals: set[Decimal]) -> Decimal | None:
    """The largest amount in the facts that is not the total of an invoice they name ("our
    invoice of AED 37,380 ... an overcharge of AED 3,600" → 3,600); none → None."""
    rest = [a for a in amounts if a not in invoice_totals]
    return max(rest) if rest else None


async def _next_ref(s: AsyncSession, tenant_id: uuid.UUID, year: int) -> str:
    """`D-YYYY-NNNN` (the Dispute Handling SOP's format), one writer at a time per tenant."""
    await s.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('dispute-ref:' || :t, 0))"),
        {"t": str(tenant_id)},
    )
    refs = (await s.scalars(select(Dispute.ref).where(Dispute.ref.like(f"D-{year}-%")))).all()
    numbers = [int(m.group(2)) for r in refs if (m := _REF.match(r))]
    return f"D-{year}-{max(numbers, default=0) + 1:04d}"


async def open_dispute(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    email_id: uuid.UUID,
    dispute_id: uuid.UUID,
    workflow_id: str | None,
    *,
    delivered_on: dt.date | None = None,
) -> Opened:
    """See the module docstring. `delivered_on` is for a caller that holds our delivery
    record (the eval; later the ERP's deliveries); the email path has none."""
    async with tenant_transaction(sessions, tenant_id) as s:
        if await s.get(Dispute, dispute_id) is not None:
            return Opened(str(dispute_id), "unchanged")
        email = (
            await s.execute(
                select(
                    EmailMessage.classification, EmailMessage.from_email, EmailMessage.received_at
                ).where(EmailMessage.id == email_id)
            )
        ).one_or_none()
        if email is None:
            return Opened(str(dispute_id), "not_opened", "email_not_found")
        if email.classification is not EmailClassification.DISPUTE:
            return Opened(str(dispute_id), "not_opened", "not_a_dispute")
        row = (
            await s.execute(
                select(ExtractedEmailFacts.facts, ExtractedEmailFacts.is_valid).where(
                    ExtractedEmailFacts.email_id == email_id
                )
            )
        ).one_or_none()
        facts = agent_view(row.facts, row.is_valid) if row is not None else None
        if facts is None:
            return Opened(str(dispute_id), "not_opened", "no_valid_facts")
        invoices = (
            (await s.execute(select(Invoice).where(Invoice.number.in_(facts.invoice_refs))))
            .scalars()
            .all()
        )
        by_refs = {i.customer_id for i in invoices}
        senders: set[uuid.UUID] = set()
        if email.from_email:
            senders = set(
                (
                    await s.scalars(
                        select(Contact.customer_id).where(
                            Contact.email == email.from_email.lower(), Contact.is_allowlisted
                        )
                    )
                ).all()
            )
        if len(by_refs) > 1 or (by_refs and senders and not by_refs & senders):
            return Opened(str(dispute_id), "not_opened", "customer_ambiguous")
        chosen = by_refs or senders
        if len(chosen) != 1:
            reason = "customer_ambiguous" if chosen else "customer_unknown"
            return Opened(str(dispute_id), "not_opened", reason)
        customer_id = next(iter(chosen))
        order = {ref: n for n, ref in enumerate(facts.invoice_refs)}
        theirs = sorted(
            (i for i in invoices if i.customer_id == customer_id), key=lambda i: order[i.number]
        )
        invoice = theirs[0] if theirs else None
        amount = claimed_amount(list(facts.amounts), {i.total_amount for i in invoices})
        opened_on = email.received_at.astimezone(UAE).date()
        ref = await _next_ref(s, tenant_id, opened_on.year)
        inserted = (
            await s.execute(
                insert(Dispute)
                .values(
                    id=dispute_id,
                    tenant_id=tenant_id,
                    ref=ref,
                    customer_id=customer_id,
                    invoice_id=invoice.id if invoice else None,
                    source_email_id=email_id,
                    claim_type=CLAIM_TYPES[facts.claim_type],
                    claimed_amount=amount,
                    status=DisputeStatus.INVESTIGATING,
                    opened_on=opened_on,
                    delivered_on=delivered_on,
                    workflow_id=workflow_id,
                )
                .on_conflict_do_nothing()
                .returning(Dispute.id)
            )
        ).scalar_one_or_none()
        if inserted is None:
            return Opened(str(dispute_id), "unchanged")
        details = {
            "dispute_id": str(dispute_id),
            "ref": ref,
            "customer_id": str(customer_id),
            "invoice_number": invoice.number if invoice else None,
            "claim_type": CLAIM_TYPES[facts.claim_type].value,
            "claimed_amount": None if amount is None else str(amount),
            "source_email_id": str(email_id),
        }
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.dispute.opened",
            aggregate_type="dispute",
            aggregate_id=dispute_id,
            payload=details,
        )
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="dispute.opened",
            subject_type="dispute",
            subject_id=dispute_id,
            details=details,
        )
    return Opened(str(dispute_id), "opened")


async def store_recommendation(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    dispute_id: uuid.UUID,
    outcome: AgentOutcome,
) -> Recommended:
    """`investigating → recommended` with the recommendation, its event and audit row, in
    one transaction. Already moved (a concurrent run, a person) → `unchanged`."""
    stored: dict[str, Any] = outcome.stored()
    async with tenant_transaction(sessions, tenant_id) as s:
        moved = (
            await s.execute(
                update(Dispute)
                .where(Dispute.id == dispute_id, Dispute.status == DisputeStatus.INVESTIGATING)
                .values(
                    status=DisputeStatus.RECOMMENDED,
                    recommendation=stored,
                    recommended_amount=outcome.amount,
                    updated_at=func.now(),
                )
                .returning(Dispute.id)
            )
        ).scalar_one_or_none()
        if moved is None:
            return Recommended(str(dispute_id), "unchanged")
        details = {
            "dispute_id": str(dispute_id),
            "action": outcome.action,
            "amount": stored["amount"],
            "stop_reason": outcome.stop_reason,
            "escalation_required": outcome.escalation_required,
            "needs_role": outcome.needs_role,
            "above_every_limit": outcome.above_every_limit,
        }
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.dispute.recommended",
            aggregate_type="dispute",
            aggregate_id=dispute_id,
            payload=details,
        )
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.AGENT,
            actor_id=None,
            action="dispute.recommended",
            subject_type="dispute",
            subject_id=dispute_id,
            details=details
            | {
                "validation_errors": outcome.validation_errors,
                "model_action": outcome.model_action,
                "tool_calls": outcome.tool_calls,
                "claims": outcome.claims,
            },
        )
    return Recommended(str(dispute_id), "recommended", outcome.action, outcome.escalation_required)


async def _current(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, dispute_id: uuid.UUID
) -> Recommended:
    async with tenant_transaction(sessions, tenant_id) as s:
        rec = await s.scalar(select(Dispute.recommendation).where(Dispute.id == dispute_id))
    return Recommended(
        str(dispute_id),
        "unchanged",
        None if rec is None else rec.get("action"),
        None if rec is None else rec.get("escalation_required"),
    )


async def recommend(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    dispute_id: uuid.UUID,
    *,
    workflow_id: str | None,
    similar_mode: SimilarMode = SIMILAR_CASES_MODE,
    limits: Limits = DEFAULT_LIMITS,
    on_progress: Callable[[], None] | None = None,
) -> tuple[Recommended, AgentOutcome | None]:
    """See the module docstring. Returns the stored result and this run's outcome (None
    when nothing ran)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await load_case(s, dispute_id)
    if case is None:
        raise LookupError(f"dispute {dispute_id} not found")
    if case.status is not DisputeStatus.INVESTIGATING:
        return await _current(sessions, tenant_id, dispute_id), None
    tools = DisputeTools(
        sessions,
        gateway,
        tenant_id,
        case,
        run_id=uuid.uuid4(),
        workflow_id=workflow_id,
        similar_mode=similar_mode,
    )
    outcome = await run_agent(
        gateway,
        tools,
        case,
        CallContext(workflow_id=workflow_id),
        limits=limits,
        on_progress=on_progress,
    )
    return await store_recommendation(sessions, tenant_id, dispute_id, outcome), outcome


async def escalate_unavailable(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, dispute_id: uuid.UUID
) -> Recommended:
    """Every attempt of the agent failed: a person decides (action `escalate`)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await load_case(s, dispute_id)
    outcome = AgentOutcome(
        action="escalate",
        amount=None,
        rationale="The dispute agent was unavailable; a person must triage this dispute.",
        claims=[],
        stop_reason="agent_unavailable",
        escalation_required=True,
    )
    if case is not None:
        escalation(case, outcome)
    return await store_recommendation(sessions, tenant_id, dispute_id, outcome)
