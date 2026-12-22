"""The collection case's steps, against the database (phase 4.1; the workflow is
`cashflow.workflows.collections`, the pure rules `cashflow.collections.cadence`).

    invoice_ids = await open_cases(sessions, tenant_id, today)            # the daily scan
    decision    = await evaluate(sessions, tenant_id, invoice_id, today)  # what now?
    drafted     = await draft_step(sessions, gateway, tenant_id, invoice_id, step, today)
    sent        = await send_step(sessions, tenant_id, invoice_id, message_id, open_mailbox)

**`evaluate` is the case's whole state machine**, in one transaction with the case row
locked: it reads the database (the invoice, its disputes, the customer's sales hold, the
promise to pay, the reminder draft and its message), moves the case, writes the audit row
and the outbox event of every move in that same transaction (ADR-006), and answers what the
workflow does next: `done`, `wait` (n days, or until a signal), `draft` (a step),
`await_decision` (a person decides on a draft) or `send` (an approved draft). A signal only
wakes the workflow; `evaluate` decides from the rows. Running it twice changes nothing.

**Order of the rules** (approved 30 Nov 2026):
1. a closed or stopped case stays so;
2. the invoice paid, credited or cancelled → `closed` (outcome paid / credited /
   cancelled); a draft not yet sent is withdrawn;
3. a person's decision on the draft is recorded (rejected → the step counts as handled;
   approved → `collection.reminder_approved`);
4. **pauses**, first that holds: a dispute on the invoice that isn't closed; the invoice's
   e-invoice rejected by the ASP (4.3: its latest decided submission is RE, until a
   resubmission is accepted); the customer's sales hold (`is_on_sales_hold`, 4.0); a
   promise to pay until its end date; no allowlisted AR/finance contact when a reminder
   is due (one task). A draft waiting when the case pauses is withdrawn (it would be
   stale when the pause ends). Every pause and resume: audit `collection_case.paused` /
   `.resumed` with its reason + outbox;
5. a draft waiting for a person → `waiting_approval`; an approved one → send it;
6. the next step (`cadence.next_step`): its date not reached → `active`, wait; the call
   step (+45) → `stopped`, outcome `call_customer`, one controller task, no email;
   otherwise → draft it.

The draft (`draft_step`) checks the sales hold again, builds the checked facts, calls the
model **outside** any transaction, then writes the `outbound_messages` draft (approval
needed: an analyst or above; a final notice a controller or above, `required_role`) and the
`collection_drafts` row in one transaction. The send (`send_step`) checks the pauses again
just before the guarded send of 3.7 (allowlist and daily caps re-checked there).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.collections import cadence as cad
from cashflow.collections.cadence import Cadence, Step
from cashflow.collections.checks import Rules, dates_in, normalise
from cashflow.collections.draft import Drafted, draft_reminder
from cashflow.collections.facts import ReminderFacts, build_facts
from cashflow.crm.holds import UAE, is_on_sales_hold
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    CollectionDraftStatus,
    CollectionOutcome,
    CollectionPause,
    CollectionStatus,
    ContactRole,
    ContactSource,
    DisputeStatus,
    EmailClassification,
    InvoiceStatus,
    OutboundStatus,
    ReplyLanguage,
    Role,
)
from cashflow.db.models.access import Tenant
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.cash import TenantBankAccount
from cashflow.db.models.collections import CollectionCase, CollectionDraft
from cashflow.db.models.crm import CustomerRelationship
from cashflow.db.models.customers import ArTask, Contact, Customer, Invoice
from cashflow.db.models.integrations import Connection
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute
from cashflow.einvoice.service import collection_block
from cashflow.events.outbox import add_event
from cashflow.llm.gateway import LlmGateway
from cashflow.mail import outbound
from cashflow.mail.outbound import OpenMailbox
from cashflow.tenancy.context import tenant_transaction

OPEN_INVOICE = (InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID)
ENDED = (CollectionStatus.CLOSED, CollectionStatus.STOPPED)
# A dispute in one of these is over: the case may go on.
DISPUTE_CLOSED = (
    DisputeStatus.RESOLVED,
    DisputeStatus.CLOSED_NO_ACTION,
    DisputeStatus.REJECTED,
)
LIVE_DRAFT = (CollectionDraftStatus.PENDING, CollectionDraftStatus.APPROVED)
AR_ROLES = (ContactRole.BILLING, ContactRole.AP)  # the customer's AR / finance people
# Where a reminder may go: our ERP's and our people's contacts, never a CRM copy (ADR-021).
CONTACT_SOURCES = (ContactSource.ERP, ContactSource.MANUAL)
RECHECK_DAYS = 7  # a pause with no end date is looked at again at least this often
DECISION_RECHECK_DAYS = 3  # a draft waiting for a person: looked at again (and on a signal)
CALL_REASON = "collection_call_customer"
NO_CONTACT_REASON = "collection_no_contact"
PROMISE_REASON = "collection_promise_unverified"
SUBJECT = "collection_case"


def collection_workflow_id(tenant_id: str | uuid.UUID, invoice_id: str | uuid.UUID) -> str:
    return f"{tenant_id}:collection:{invoice_id}"


class CaseError(Exception):
    """A person's action that can't be done (the API's problem answer)."""

    def __init__(self, slug: str, title: str, status: int, detail: str | None = None) -> None:
        super().__init__(title)
        self.slug, self.title, self.status, self.detail = slug, title, status, detail


@dataclass(frozen=True, slots=True)
class Decision:
    kind: str  # done | wait | draft | await_decision | send
    wait_days: int | None = None  # wait: days; None = until a signal (with a recheck)
    step: int | None = None  # draft
    message_id: str | None = None  # await_decision | send
    reason: str | None = None


# ------------------------------------------------------------------ reading
async def load_cadence(s: AsyncSession) -> Cadence:
    """The tenant's cadence (RLS on `tenants`: the only row is the session's tenant)."""
    row = (
        await s.execute(
            select(
                Tenant.dunning_friendly_day,
                Tenant.dunning_firm_day,
                Tenant.dunning_final_day,
                Tenant.dunning_stop_day,
                Tenant.dunning_pre_due,
            )
        )
    ).one()
    return Cadence(*row)


async def recipient(s: AsyncSession, customer_id: uuid.UUID) -> Contact | None:
    """The customer's allowlisted AR / finance contact (billing first, then AP; the oldest
    first): from the ERP or added by a person, **never** a CRM copy."""
    return (
        await s.execute(
            select(Contact)
            .where(
                Contact.customer_id == customer_id,
                Contact.is_allowlisted.is_(True),
                Contact.role.in_(AR_ROLES),
                Contact.source.in_(CONTACT_SOURCES),
            )
            .order_by(Contact.role != ContactRole.BILLING, Contact.created_at, Contact.id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def _open_dispute(s: AsyncSession, invoice_id: uuid.UUID) -> Dispute | None:
    return (
        await s.execute(
            select(Dispute)
            .where(Dispute.invoice_id == invoice_id, Dispute.status.not_in(DISPUTE_CLOSED))
            .order_by(Dispute.opened_on.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _live_draft(
    s: AsyncSession, case_id: uuid.UUID
) -> tuple[CollectionDraft, OutboundMessage] | None:
    row = (
        await s.execute(
            select(CollectionDraft, OutboundMessage)
            .join(OutboundMessage, OutboundMessage.id == CollectionDraft.message_id)
            .where(CollectionDraft.case_id == case_id, CollectionDraft.status.in_(LIVE_DRAFT))
            .order_by(CollectionDraft.created_at.desc())
            .limit(1)
            .with_for_update(of=CollectionDraft)
        )
    ).one_or_none()
    return None if row is None else (row[0], row[1])


async def _lock(s: AsyncSession, invoice_id: uuid.UUID) -> CollectionCase:
    case = (
        await s.execute(
            select(CollectionCase)
            .where(CollectionCase.invoice_id == invoice_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if case is None:
        raise LookupError(f"no collection case for invoice {invoice_id}")
    return case


def uae_date(at: dt.datetime | None) -> dt.date | None:
    return None if at is None else at.astimezone(UAE).date()


# ------------------------------------------------------------------ writing helpers
def _facts(case: CollectionCase, **more: Any) -> dict[str, Any]:
    return {"case_id": str(case.id), "invoice_id": str(case.invoice_id)} | more


async def _log(
    s: AsyncSession,
    case: CollectionCase,
    action: str,
    *,
    event: str | None = None,
    actor: uuid.UUID | None = None,
    **details: Any,
) -> None:
    """One audit row (`collection_case.<action>`) and, when named, one outbox event in the
    caller's transaction. Free text (a person's comment) goes to the audit row only."""
    facts = _facts(case, **details)
    await audit.append(
        s,
        tenant_id=case.tenant_id,
        actor_type=ActorType.USER if actor else ActorType.SYSTEM,
        actor_id=actor,
        action=f"{SUBJECT}.{action}",
        subject_type=SUBJECT,
        subject_id=case.id,
        details=facts,
    )
    if event is not None:
        await add_event(
            s,
            tenant_id=case.tenant_id,
            event_type=f"collection.{event}",
            aggregate_type=SUBJECT,
            aggregate_id=case.id,
            payload={k: v for k, v in facts.items() if k != "comment"},
        )


async def _task(
    s: AsyncSession,
    case: CollectionCase,
    reason: str,
    title: str,
    role: Role,
    **details: Any,
) -> uuid.UUID:
    """One open task per case and reason (a repeated evaluation adds none)."""
    existing = await s.scalar(
        select(ArTask.id).where(
            ArTask.details["case_id"].astext == str(case.id),
            ArTask.details["reason"].astext == reason,
            ArTask.status == ArTaskStatus.OPEN,
        )
    )
    if existing is not None:
        return existing
    task = ArTask(
        tenant_id=case.tenant_id,
        kind=ArTaskKind.MANUAL_ACTION,
        invoice_id=case.invoice_id,
        title=title,
        details={
            "case_id": str(case.id),
            "customer_id": str(case.customer_id),
            "reason": reason,
            **details,
        },
        assignee_role=role,
    )
    s.add(task)
    await s.flush()
    return task.id


async def _close_tasks(s: AsyncSession, case: CollectionCase, reason: str) -> None:
    await s.execute(
        update(ArTask)
        .where(
            ArTask.details["case_id"].astext == str(case.id),
            ArTask.details["reason"].astext == reason,
            ArTask.status == ArTaskStatus.OPEN,
        )
        .values(status=ArTaskStatus.DONE, updated_at=func.now())
    )


async def _withdraw(
    s: AsyncSession,
    case: CollectionCase,
    draft: CollectionDraft,
    message: OutboundMessage,
    why: str,
) -> None:
    """A draft not sent yet becomes stale (the case paused, ended or a person skipped it):
    the draft `withdrawn`, its message `discarded` (never sent from there)."""
    draft.status = CollectionDraftStatus.WITHDRAWN
    if message.status in (OutboundStatus.DRAFT, OutboundStatus.APPROVED):
        message.status = OutboundStatus.DISCARDED
    await s.flush()
    await _log(s, case, "reminder_withdrawn", draft_id=str(draft.id), step=draft.step, why=why)


async def _end(
    s: AsyncSession,
    case: CollectionCase,
    status: CollectionStatus,
    outcome: CollectionOutcome,
    *,
    actor: uuid.UUID | None = None,
    comment: str | None = None,
) -> None:
    live = await _live_draft(s, case.id)
    if live is not None:
        await _withdraw(s, case, *live, why=outcome.value)
    case.status, case.outcome, case.paused_reason = status, outcome, None
    case.next_action_on, case.ended_at = None, dt.datetime.now(dt.UTC)
    if outcome is CollectionOutcome.STOPPED_BY_PERSON:
        case.stopped_by = actor
    await s.flush()
    for reason in (NO_CONTACT_REASON, PROMISE_REASON):
        await _close_tasks(s, case, reason)
    details: dict[str, Any] = {"outcome": outcome.value, "status": status.value}
    if actor is not None:
        details |= {"by": "person", "comment": comment}
    await _log(s, case, "closed", event="case_closed", actor=actor, **details)


# ------------------------------------------------------------------ the daily scan
async def open_cases(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, today: dt.date
) -> list[str]:
    """`CollectionsScan`'s step: a case row for every open / partially paid invoice whose
    first step's date has come (the due date + the friendly day, or 3 days before the due
    date with the pre-due reminder on) and that has no case yet; returns the invoice ids of
    every case not ended (new and running), so the scan can (re)start their workflows."""
    async with tenant_transaction(sessions, tenant_id) as s:
        cad_ = await load_cadence(s)
        first = cad_.steps()[0]
        latest_due = today - dt.timedelta(days=cad_.offset(first))
        due = (
            await s.execute(
                select(Invoice.id, Invoice.customer_id).where(
                    Invoice.status.in_(OPEN_INVOICE),
                    Invoice.due_date <= latest_due,
                    ~select(CollectionCase.id)
                    .where(CollectionCase.invoice_id == Invoice.id)
                    .exists(),
                )
            )
        ).all()
        for invoice_id, customer_id in due:
            case = CollectionCase(
                tenant_id=tenant_id,
                invoice_id=invoice_id,
                customer_id=customer_id,
                workflow_id=collection_workflow_id(tenant_id, invoice_id),
            )
            s.add(case)
            await s.flush()
            await _log(s, case, "opened", today=today.isoformat())
        running = await s.scalars(
            select(CollectionCase.invoice_id)
            .where(CollectionCase.status.not_in(ENDED))
            .order_by(CollectionCase.created_at, CollectionCase.id)
        )
        return [str(i) for i in running]


# ------------------------------------------------------------------ the state machine
async def _pause_reason(
    s: AsyncSession, case: CollectionCase, today: dt.date
) -> tuple[CollectionPause | None, dt.date | None, dict[str, Any]]:
    """The first pause that holds (rule 4), its end date when it has one, and its facts."""
    dispute = await _open_dispute(s, case.invoice_id)
    if dispute is not None:
        return CollectionPause.DISPUTE, None, {"dispute_id": str(dispute.id), "ref": dispute.ref}
    rejected = await collection_block(s, case.invoice_id)
    if rejected is not None:
        return (
            CollectionPause.EINVOICE_REJECTED,
            None,
            {"submission_id": str(rejected.submission_id), "reason_code": rejected.reason_code},
        )
    hold = await is_on_sales_hold(s, case.tenant_id, case.customer_id)
    if hold is not None:
        return CollectionPause.SALES_HOLD, None, {"sales_hold_id": str(hold.hold_id)}
    if case.promised_until is not None and today <= case.promised_until:
        return (
            CollectionPause.PROMISE_TO_PAY,
            case.promised_until,
            {"until": case.promised_until.isoformat(), "email_id": str(case.promise_email_id)},
        )
    return None, None, {}


def _days(until: dt.date | None, today: dt.date) -> int:
    if until is None:
        return RECHECK_DAYS
    return max((until - today).days, 1)


async def evaluate(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID,
    today: dt.date,
) -> Decision:
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await _lock(s, invoice_id)
        return await _evaluate(s, case, today)


async def _evaluate(s: AsyncSession, case: CollectionCase, today: dt.date) -> Decision:
    # 1.
    if case.status in ENDED:
        return Decision("done", reason=case.outcome.value if case.outcome else None)
    case.evaluated_on = today  # the case page's "as of" (Demo 4 finding 6)
    invoice = await s.get(Invoice, case.invoice_id)
    if invoice is None:  # pragma: no cover - a composite FK keeps it
        raise LookupError(f"invoice {case.invoice_id} not found")
    # 2.
    if invoice.status not in OPEN_INVOICE:
        outcome = {
            InvoiceStatus.PAID: CollectionOutcome.PAID,
            InvoiceStatus.CREDITED: CollectionOutcome.CREDITED,
        }.get(invoice.status, CollectionOutcome.CANCELLED)
        await _end(s, case, CollectionStatus.CLOSED, outcome)
        return Decision("done", reason=outcome.value)
    # 3.
    live = await _live_draft(s, case.id)
    if live is not None:
        draft, message = live
        if (
            message.status is OutboundStatus.DISCARDED
            and draft.status is CollectionDraftStatus.PENDING
        ):
            draft.status = CollectionDraftStatus.REJECTED
            case.step = max(case.step if case.step is not None else -1, draft.step)
            await s.flush()
            await _log(s, case, "reminder_rejected", draft_id=str(draft.id), step=draft.step)
            live = None
        elif (
            message.status is OutboundStatus.APPROVED
            and draft.status is CollectionDraftStatus.PENDING
        ):
            draft.status = CollectionDraftStatus.APPROVED
            await s.flush()
            await _log(
                s,
                case,
                "reminder_approved",
                event="reminder_approved",
                draft_id=str(draft.id),
                message_id=str(message.id),
                step=draft.step,
                approved_by=str(message.approved_by),
            )
        elif message.status in (OutboundStatus.SENT, OutboundStatus.BLOCKED, OutboundStatus.FAILED):
            # The send finished but its record of the step didn't (a crash between the two):
            # catch up here, so the case never asks to send a message that can't be sent.
            draft.status = {
                OutboundStatus.SENT: CollectionDraftStatus.SENT,
                OutboundStatus.BLOCKED: CollectionDraftStatus.BLOCKED,
            }.get(message.status, CollectionDraftStatus.FAILED)
            case.step = max(case.step if case.step is not None else -1, draft.step)
            if message.status is OutboundStatus.SENT:
                case.last_sent_at = message.sent_at
            await s.flush()
            await _log(
                s, case, f"reminder_{draft.status.value}", draft_id=str(draft.id), caught_up=True
            )
            live = None
    # 4.
    cadence = await load_cadence(s)
    reason, until, why = await _pause_reason(s, case, today)
    upcoming = None
    if reason is None and live is None:
        upcoming = cad.next_step(
            cadence, invoice.due_date, today, case.step, uae_date(case.last_sent_at)
        )
        due_now = upcoming is not None and upcoming.on <= today
        if (
            due_now
            and upcoming is not None
            and upcoming.step is not Step.CALL
            and await recipient(s, case.customer_id) is None
        ):
            reason, why = CollectionPause.NO_CONTACT, {"step": int(upcoming.step)}
    if reason is not None:
        if live is not None:
            await _withdraw(s, case, *live, why=reason.value)
        changed = case.status is not CollectionStatus.PAUSED or case.paused_reason is not reason
        case.status, case.paused_reason, case.next_action_on = (
            CollectionStatus.PAUSED,
            reason,
            until,
        )
        await s.flush()
        if reason is CollectionPause.NO_CONTACT:
            await _task(
                s,
                case,
                NO_CONTACT_REASON,
                f"No allowlisted AR contact for invoice {invoice.number}: add one, then the"
                " reminder is drafted",
                Role.ANALYST,
                invoice_number=invoice.number,
            )
        if changed:
            await _log(s, case, "paused", event="case_paused", reason=reason.value, **why)
        return Decision("wait", wait_days=_days(until, today), reason=reason.value)
    if case.status is CollectionStatus.PAUSED:
        was = case.paused_reason
        case.status, case.paused_reason = CollectionStatus.ACTIVE, None
        await s.flush()
        if was is CollectionPause.NO_CONTACT:
            await _close_tasks(s, case, NO_CONTACT_REASON)
        await _log(s, case, "resumed", event="case_resumed", was=was.value if was else None)
    # 5.
    if live is not None:
        draft, message = live
        case.next_action_on = None
        if draft.status is CollectionDraftStatus.APPROVED:
            case.status = CollectionStatus.ACTIVE
            await s.flush()
            return Decision("send", message_id=str(message.id), step=draft.step)
        case.status = CollectionStatus.WAITING_APPROVAL
        await s.flush()
        return Decision("await_decision", DECISION_RECHECK_DAYS, message_id=str(message.id))
    # 6.
    if upcoming is None:  # every step handled (only possible after the call step)
        await _end(s, case, CollectionStatus.STOPPED, CollectionOutcome.CALL_CUSTOMER)
        return Decision("done", reason=CollectionOutcome.CALL_CUSTOMER.value)
    case.status = CollectionStatus.ACTIVE
    if upcoming.on > today:
        case.next_action_on = upcoming.on
        await s.flush()
        return Decision("wait", wait_days=_days(upcoming.on, today), step=int(upcoming.step))
    if upcoming.step is Step.CALL:
        task_id = await _task(
            s,
            case,
            CALL_REASON,
            f"Call the customer about invoice {invoice.number}: "
            f"{cad.days_overdue(invoice.due_date, today)} days overdue, reminders have ended",
            Role.CONTROLLER,
            invoice_number=invoice.number,
        )
        case.step = int(Step.CALL)
        await s.flush()
        await _log(s, case, "call_task_opened", task_id=str(task_id), step=int(Step.CALL))
        await _end(s, case, CollectionStatus.STOPPED, CollectionOutcome.CALL_CUSTOMER)
        return Decision("done", reason=CollectionOutcome.CALL_CUSTOMER.value)
    case.next_action_on = None
    await s.flush()
    return Decision("draft", step=int(upcoming.step))


# ------------------------------------------------------------------ the draft
@dataclass(frozen=True, slots=True)
class Prepared:
    facts: ReminderFacts
    rules: Rules
    contact_id: uuid.UUID
    to_email: str


async def tenant_domains(s: AsyncSession) -> list[str]:
    """The tenant's own email domains (its mailbox connections' addresses): the only
    domains a reminder may name in a link or an address."""
    configs = await s.scalars(select(Connection.config))
    out = set()
    for c in configs:
        for key in ("email", "address", "mailbox"):
            value = (c or {}).get(key)
            if isinstance(value, str) and "@" in value:
                out.add(value.rsplit("@", 1)[1].lower())
    return sorted(out)


async def prepare(
    s: AsyncSession, case: CollectionCase, step: Step, today: dt.date
) -> Prepared | None:
    """The checked facts for this step, or None when there is nobody to write to or no
    bank account to pay into (then nothing is drafted)."""
    invoice = await s.get(Invoice, case.invoice_id)
    customer = await s.get(Customer, case.customer_id)
    contact = await recipient(s, case.customer_id)
    account = (
        await s.execute(
            select(TenantBankAccount)
            .order_by(TenantBankAccount.created_at, TenantBankAccount.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if invoice is None or customer is None or contact is None or account is None:
        return None
    tenant = (await s.execute(select(Tenant.name, Tenant.invoice_number_pattern))).one()
    seller = tenant.name
    tier = await s.scalar(
        select(CustomerRelationship.rating).where(
            CustomerRelationship.customer_id == case.customer_id
        )
    )
    language = (contact.preferred_language or customer.preferred_language).value
    facts = build_facts(
        seller_name=seller or "",
        customer_name=customer.name,
        contact_name=contact.name,
        invoice_number=invoice.number,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        currency=invoice.currency,
        open_amount=invoice.open_amount,
        invoice_total=invoice.total_amount,
        today=today,
        step=step,
        language=language,
        relationship_tier=tier,
        iban=account.iban,
        bank_label=account.label,
    )
    ibans = list(await s.scalars(select(TenantBankAccount.iban)))
    rules = Rules(
        facts, ibans, await tenant_domains(s), invoice_pattern=tenant.invoice_number_pattern
    )
    return Prepared(facts, rules, contact.id, contact.email)


@dataclass(frozen=True, slots=True)
class DraftDone:
    outcome: str  # drafted | unchanged | not_due | no_recipient
    message_id: str | None = None
    source: str | None = None
    fallback_reason: str | None = None


async def _still_due(s: AsyncSession, case: CollectionCase, step: Step) -> str | None:
    """Why this step must not be drafted now (None = go on)."""
    if case.status in ENDED or case.status is CollectionStatus.PAUSED:
        return "not_due"
    if case.step is not None and case.step >= step:
        return "not_due"
    if await _live_draft(s, case.id) is not None:
        return "unchanged"
    # 4.3: a rejected e-invoice is not a valid tax invoice yet: no reminder about it.
    if await collection_block(s, case.invoice_id) is not None:
        return "not_due"
    # The sales hold is checked again right before drafting (4.0's promise to 4.1).
    if await is_on_sales_hold(s, case.tenant_id, case.customer_id) is not None:
        return "not_due"
    return None


async def draft_step(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID,
    step: int,
    today: dt.date,
    workflow_id: str | None = None,
) -> DraftDone:
    the_step = Step(step)
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await _lock(s, invoice_id)
        stop = await _still_due(s, case, the_step)
        if stop is not None:
            return DraftDone(stop)
        prepared = await prepare(s, case, the_step, today)
    if prepared is None:
        return DraftDone("no_recipient")
    drafted = await draft_reminder(gateway, tenant_id, prepared.facts, prepared.rules, workflow_id)
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await _lock(s, invoice_id)
        stop = await _still_due(s, case, the_step)
        if stop is not None:
            return DraftDone(stop)
        message = await _store_draft(s, case, the_step, prepared, drafted)
    return DraftDone("drafted", str(message.id), drafted.source, drafted.fallback_reason)


async def _store_draft(
    s: AsyncSession, case: CollectionCase, step: Step, p: Prepared, d: Drafted
) -> OutboundMessage:
    message = OutboundMessage(
        tenant_id=case.tenant_id,
        collection_case_id=case.id,
        to_contact_id=p.contact_id,
        to_email=p.to_email,
        subject=d.subject[:300],
        body=d.body,
        language=ReplyLanguage(d.language),
        template=d.template,
        required_role=Role.CONTROLLER.value if step is Step.FINAL_NOTICE else None,
    )
    s.add(message)
    await s.flush()
    draft = CollectionDraft(
        tenant_id=case.tenant_id,
        case_id=case.id,
        message_id=message.id,
        step=int(step),
        tone=cad.TONES[step],
        language=ReplyLanguage(d.language),
        body=d.body,
        source=d.source,
        prompt=d.prompt,
        model=d.model,
        fallback_reason=d.fallback_reason,
        checks=d.checks_json(),
    )
    s.add(draft)
    case.status, case.next_action_on = CollectionStatus.WAITING_APPROVAL, None
    await s.flush()
    await _log(
        s,
        case,
        "reminder_drafted",
        event="reminder_drafted",
        draft_id=str(draft.id),
        message_id=str(message.id),
        step=int(step),
        source=d.source,
        fallback_reason=d.fallback_reason,
        failed_checks=[i.code for i in d.issues],
        needs_role=message.required_role,
    )
    return message


# ------------------------------------------------------------------ the send
@dataclass(frozen=True, slots=True)
class SendDone:
    outcome: str  # sent | blocked | failed | not_sendable | withdrawn | not_approved
    reason: str | None = None


async def send_step(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    invoice_id: uuid.UUID,
    message_id: uuid.UUID,
    open_mailbox: OpenMailbox,
    today: dt.date,
) -> SendDone:
    """The pauses are checked again right before sending (a dispute, a sales hold or a
    payment that came in after the approval); then the 3.7 guarded send, last."""
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await _lock(s, invoice_id)
        live = await _live_draft(s, case.id)
        if live is None or live[1].id != message_id:
            return SendDone("not_approved")
        draft, message = live
        if draft.status is not CollectionDraftStatus.APPROVED:
            return SendDone("not_approved")
        invoice = await s.get(Invoice, case.invoice_id)
        reason, _, _ = await _pause_reason(s, case, today)
        if (
            invoice is None
            or invoice.status not in OPEN_INVOICE
            or reason is not None
            or (case.status in ENDED)
        ):
            why = reason.value if reason is not None else "invoice_not_open"
            await _withdraw(s, case, draft, message, why=why)
            return SendDone("withdrawn", why)
    sent = await outbound.send_message(sessions, tenant_id, message_id, open_mailbox)
    async with tenant_transaction(sessions, tenant_id) as s:
        case = await _lock(s, invoice_id)
        draft = (
            await s.execute(
                select(CollectionDraft)
                .where(CollectionDraft.message_id == message_id)
                .with_for_update()
            )
        ).scalar_one()
        outcome = "sent" if sent.outcome == "already_sent" else sent.outcome
        if outcome == "sent" and draft.status is not CollectionDraftStatus.SENT:
            draft.status = CollectionDraftStatus.SENT
            case.step = max(case.step if case.step is not None else -1, draft.step)
            case.last_sent_at = dt.datetime.now(dt.UTC)
            case.status = CollectionStatus.ACTIVE
            await s.flush()
            await _log(
                s,
                case,
                "reminder_sent",
                event="reminder_sent",
                draft_id=str(draft.id),
                message_id=str(message_id),
                step=draft.step,
            )
        elif outcome in ("blocked", "failed") and draft.status is CollectionDraftStatus.APPROVED:
            draft.status = (
                CollectionDraftStatus.BLOCKED
                if outcome == "blocked"
                else CollectionDraftStatus.FAILED
            )
            # The step counts as handled: the next one follows on its date (a person sees
            # the blocked message and its reason on the case).
            case.step = max(case.step if case.step is not None else -1, draft.step)
            case.status = CollectionStatus.ACTIVE
            await s.flush()
            await _log(s, case, f"reminder_{outcome}", draft_id=str(draft.id), reason=sent.reason)
    return SendDone(outcome, sent.reason)


# ------------------------------------------------------------------ a person's actions
async def _case_for_person(s: AsyncSession, case_id: uuid.UUID) -> CollectionCase:
    case = (
        await s.execute(
            select(CollectionCase).where(CollectionCase.id == case_id).with_for_update()
        )
    ).scalar_one_or_none()
    if case is None:
        raise CaseError("not-found", "No such collection case", 404)
    if case.status in ENDED:
        raise CaseError(
            "case-ended", "This case has ended", 409, f"Its status is {case.status.value}."
        )
    return case


async def stop_case(
    s: AsyncSession, user_id: uuid.UUID, case_id: uuid.UUID, comment: str
) -> CollectionCase:
    """A person ends the automation for this invoice (a comment is required: why)."""
    if not comment.strip():
        raise CaseError("comment-required", "Say why the reminders stop", 422)
    case = await _case_for_person(s, case_id)
    await _end(
        s,
        case,
        CollectionStatus.STOPPED,
        CollectionOutcome.STOPPED_BY_PERSON,
        actor=user_id,
        comment=comment.strip(),
    )
    return case


async def skip_step(
    s: AsyncSession, user_id: uuid.UUID, case_id: uuid.UUID, comment: str | None, today: dt.date
) -> CollectionCase:
    """A person skips the waiting draft's step (or, with none waiting, the next step): it
    counts as handled and the case goes on to the step after it, on its own date."""
    case = await _case_for_person(s, case_id)
    live = await _live_draft(s, case.id)
    if live is not None:
        skipped = live[0].step
        await _withdraw(s, case, *live, why="skipped")
    else:
        invoice = await s.get(Invoice, case.invoice_id)
        nxt = (
            None
            if invoice is None
            else cad.next_step(
                await load_cadence(s),
                invoice.due_date,
                today,
                case.step,
                uae_date(case.last_sent_at),
            )
        )
        if nxt is None or nxt.step is Step.CALL:
            raise CaseError("nothing-to-skip", "No reminder step left to skip", 409)
        skipped = int(nxt.step)
    case.step = max(case.step if case.step is not None else -1, skipped)
    if case.status is CollectionStatus.WAITING_APPROVAL:
        case.status = CollectionStatus.ACTIVE
    await s.flush()
    await _log(
        s, case, "step_skipped", event="step_skipped", actor=user_id, step=skipped, comment=comment
    )
    return case


# ------------------------------------------------------------------ an assistant's request (4.4)
@dataclass(frozen=True, slots=True)
class ReminderRequest:
    """What `request_reminder` found. `outcome`: `requested` (the case was asked to look
    again now; it drafts the due step and a person approves it in the app), `waiting` (a
    draft already waits for a person), `not_due` (the next step's date is `on`), or
    `not_possible` (`reason`: invoice_not_open, no_case, case_ended, paused:<why>,
    call_step, no_step_left)."""

    outcome: str
    case_id: uuid.UUID | None = None
    step: int | None = None
    on: dt.date | None = None
    reason: str | None = None
    message_id: uuid.UUID | None = None


async def request_reminder(
    s: AsyncSession,
    invoice: Invoice,
    user_id: uuid.UUID,
    client_id: str,
    today: dt.date,
) -> ReminderRequest:
    """An MCP client asks for a reminder on `invoice` (4.4, the `propose_reminder` tool).

    It **never drafts or sends** anything itself and never jumps the cadence: it reads the
    case with the same rules as `evaluate` (read-only) and, only when a step is due now with
    nothing in the way, writes `collection_case.reminder_requested` (audit, actor = the
    person, `via: mcp`, the client id) + the outbox event `collection.reminder_requested`,
    which the collections relay turns into a `case_changed` signal: the case's own workflow
    then drafts, and the draft waits for a person's approval like any other."""
    if invoice.status not in OPEN_INVOICE:
        return ReminderRequest("not_possible", reason="invoice_not_open")
    case = (
        await s.execute(
            select(CollectionCase).where(CollectionCase.invoice_id == invoice.id).with_for_update()
        )
    ).scalar_one_or_none()
    if case is None:
        return ReminderRequest("not_possible", reason="no_case")
    if case.status in ENDED:
        return ReminderRequest("not_possible", case_id=case.id, reason="case_ended")
    live = await _live_draft(s, case.id)
    if live is not None:
        draft, message = live
        return ReminderRequest("waiting", case_id=case.id, step=draft.step, message_id=message.id)
    reason, until, _ = await _pause_reason(s, case, today)
    if reason is None and case.status is CollectionStatus.PAUSED and case.paused_reason:
        reason = case.paused_reason  # no allowlisted contact: rechecked by `evaluate`
    if reason is not None:
        return ReminderRequest(
            "not_possible", case_id=case.id, on=until, reason=f"paused:{reason.value}"
        )
    upcoming = cad.next_step(
        await load_cadence(s), invoice.due_date, today, case.step, uae_date(case.last_sent_at)
    )
    if upcoming is None:
        return ReminderRequest("not_possible", case_id=case.id, reason="no_step_left")
    if upcoming.step is Step.CALL:
        return ReminderRequest(
            "not_possible", case_id=case.id, step=int(upcoming.step), reason="call_step"
        )
    if upcoming.on > today:
        return ReminderRequest("not_due", case_id=case.id, step=int(upcoming.step), on=upcoming.on)
    await _log(
        s,
        case,
        "reminder_requested",
        event="reminder_requested",
        actor=user_id,
        step=int(upcoming.step),
        via="mcp",
        client_id=client_id,
    )
    return ReminderRequest("requested", case_id=case.id, step=int(upcoming.step))


# ------------------------------------------------------------------ a promise to pay
def date_in_email(promised: dt.date, subject: str, body_text: str | None) -> bool:
    """The grounding rule for a promised date: it must be **written in the email** (any of
    the usual forms: 2026-12-20, 20/12/2026, 20 December 2026, December 20, 20 ديسمبر,
    Arabic-Indic digits). A date the model worked out ("next Thursday") is not grounded."""
    text = normalise(f"{subject}\n{(body_text or '')[:8000]}")
    found, _ = dates_in(text, promised.year)
    return promised in found


@dataclass(frozen=True, slots=True)
class PromiseDone:
    outcome: str  # recorded | not_a_promise | unknown_sender | no_case
    invoice_ids: Sequence[str] = ()
    grounded: bool = False


async def record_promise(
    s: AsyncSession, tenant_id: uuid.UUID, email_id: uuid.UUID, today: dt.date
) -> PromiseDone:
    """A `promise_to_pay` email whose facts passed the grounding check, from an allowlisted
    contact of the customer: its cases (the invoices it names, else all the customer's
    running cases) pause until the promised date + 3 days. A promised date not written in
    the email → 7 days, and a task says so."""
    email = await s.get(EmailMessage, email_id)
    facts_row = (
        await s.execute(select(ExtractedEmailFacts).where(ExtractedEmailFacts.email_id == email_id))
    ).scalar_one_or_none()
    if (
        email is None
        or facts_row is None
        or not facts_row.is_valid
        or email.classification is not EmailClassification.PROMISE_TO_PAY
    ):
        return PromiseDone("not_a_promise")
    sender = (email.from_email or "").strip().lower()
    contacts = list(
        await s.scalars(
            select(Contact).where(
                func.lower(Contact.email) == sender,
                Contact.is_allowlisted.is_(True),
                Contact.source.in_(CONTACT_SOURCES),
            )
        )
    )
    if len({c.customer_id for c in contacts}) != 1:
        return PromiseDone("unknown_sender")
    customer_id = contacts[0].customer_id
    refs = [str(r).upper() for r in facts_row.facts.get("invoice_refs") or []]
    query = (
        select(CollectionCase)
        .join(Invoice, Invoice.id == CollectionCase.invoice_id)
        .where(CollectionCase.customer_id == customer_id, CollectionCase.status.not_in(ENDED))
        .with_for_update(of=CollectionCase)
    )
    if refs:
        query = query.where(Invoice.number.in_(refs))
    cases = list(await s.scalars(query))
    if not cases:
        return PromiseDone("no_case")
    raw = facts_row.facts.get("promised_pay_date")
    promised = dt.date.fromisoformat(raw) if isinstance(raw, str) else None
    grounded = (
        promised is not None
        and promised >= today
        and date_in_email(promised, email.subject, email.body_text)
    )
    if grounded and promised is not None:
        until = promised + dt.timedelta(days=cad.PROMISE_GRACE_DAYS)
    else:
        until = today + dt.timedelta(days=cad.UNVERIFIED_PROMISE_DAYS)
    for case in cases:
        case.promised_until, case.promise_email_id = until, email_id
        await s.flush()
        await _log(
            s,
            case,
            "promise_recorded",
            email_id=str(email_id),
            promised_date=promised.isoformat() if promised else None,
            grounded=grounded,
            pause_until=until.isoformat(),
        )
        if not grounded:
            await _task(
                s,
                case,
                PROMISE_REASON,
                "Promise to pay without a date we could find in the email: reminders paused"
                f" 7 days (until {until.isoformat()}). Check the email and the date.",
                Role.ANALYST,
                email_id=str(email_id),
            )
    return PromiseDone("recorded", [str(c.invoice_id) for c in cases], grounded)
