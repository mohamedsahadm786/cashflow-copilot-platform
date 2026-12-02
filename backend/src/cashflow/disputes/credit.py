"""The credit-note saga's steps, as plain functions over the database (phase 3.7).

The `CreditNoteSaga` workflow (`cashflow.workflows.credit_notes`) calls each through one
activity; each is **safe to run again** (Temporal retries, a worker dies mid-step):

| Step | Function | Idempotent because |
|---|---|---|
| 1 | `create_in_erp` | our row holds the ERP id once created; before that, the connector |
|   |                 | looks it up by `ref` (= the dispute's number) before creating one |
| 2 | `einvoice_mode`, `record_einvoice` | conditional status moves; one task per reason |
| 3 | `resolve` | a resolved dispute is left alone (`unchanged`) |
| 4 | `draft_reply` | `UNIQUE (tenant, dispute, template)`: the existing draft is returned |
| 6 | `cashflow.mail.outbound.send_message` | the status gate + the send's idempotency key |

**The compensation policy** (`failed`; approved 27 Nov 2026): **never reverse a credit
note automatically.** A credit note is a legal document the ERP numbered; reversing it is
an accounting decision for a person.
- The ERP **refused** step 1 (`PermanentConnectorError`: more than the invoice owes, the
  invoice not open, no ERP connected): nothing was created there → the credit note
  `cancelled`, the dispute back to `recommended` with a **new `decision_id`** (a new round:
  the same people may decide again, every earlier decision stays in `approvals`) + a task.
- Step 1 **failed after every retry** (the ERP timed out or was down): whether it created
  the credit note is unknown → `needs_manual_action` + a task naming the `ref` to look up.
- **Any later step** failed for good: the credit note exists → `needs_manual_action` (if
  the dispute isn't resolved yet) + a task holding the ERP id and number.
- The e-invoice was rejected (MLS `RE`): the credit note `rejected` + an `einvoice_rejected`
  task "fix the credit note in the ERP"; the dispute is **not** resolved.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.connectors.base import CreditNoteDTO, ErpConnector, PermanentConnectorError
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ConnectionKind,
    ConnectionStatus,
    ContactRole,
    CreditNoteStatus,
    DecidedAction,
    DisputeOutcome,
    DisputeStatus,
    InvoiceStatus,
    OutboundStatus,
    Role,
)
from cashflow.db.models.access import Tenant
from cashflow.db.models.actions import CreditNote, OutboundMessage
from cashflow.db.models.customers import ArTask, Contact, Customer, Invoice
from cashflow.db.models.integrations import Connection
from cashflow.db.models.mail import EmailMessage
from cashflow.db.models.search import Dispute
from cashflow.disputes.reply import ReplyFacts, render_reply, reply_language
from cashflow.events.outbox import add_event
from cashflow.tenancy.context import tenant_transaction

UAE = dt.timezone(dt.timedelta(hours=4))
OpenErp = Callable[[AsyncSession, uuid.UUID], Awaitable[ErpConnector | None]]
NOT_LIVE = (CreditNoteStatus.CANCELLED,)  # any other status is the dispute's live credit note
CREATED = frozenset(
    {
        CreditNoteStatus.CREATED_IN_ERP,
        CreditNoteStatus.E_INVOICE_SUBMITTED,
        CreditNoteStatus.ACCEPTED,
    }
)
# Who gets the reply when the dispute's sender isn't an allowlisted contact of the customer.
CONTACT_ORDER = {
    ContactRole.AP: 0,
    ContactRole.BILLING: 1,
    ContactRole.OWNER: 2,
    ContactRole.OTHER: 3,
}
MLS_ACCEPTED = frozenset({"AB", "AP"})
INVOICES_ONLY_ASP = "mock://asp"  # 4.3's mock ASP: invoices only (see `einvoice_mode`)


class StateError(ValueError):
    """A step called in a state it can't act on (a bug or a person's change meanwhile):
    retrying can't fix it, so the activity fails at once and the saga compensates."""


@dataclass(frozen=True, slots=True)
class Step:
    outcome: str
    credit_note_id: str | None = None
    message_id: str | None = None
    reason: str | None = None


async def _live_note(
    s: AsyncSession, dispute_id: uuid.UUID, lock: bool = True
) -> CreditNote | None:
    q = select(CreditNote).where(
        CreditNote.dispute_id == dispute_id, CreditNote.status.not_in(NOT_LIVE)
    )
    return (await s.execute(q.with_for_update() if lock else q)).scalar_one_or_none()


async def _log(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    action: str,
    subject_type: str,
    subject_id: uuid.UUID,
    **details: Any,
) -> None:
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        details=details,
    )


async def _task(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    dispute: Dispute,
    reason: str,
    title: str,
    kind: ArTaskKind = ArTaskKind.MANUAL_ACTION,
    **details: Any,
) -> uuid.UUID:
    """One open task per dispute and reason: a retried step adds none."""
    existing = await s.scalar(
        select(ArTask.id).where(
            ArTask.details["dispute_id"].astext == str(dispute.id),
            ArTask.details["reason"].astext == reason,
            ArTask.status == "open",
        )
    )
    if existing is not None:
        return existing
    task = ArTask(
        tenant_id=tenant_id,
        kind=kind,
        invoice_id=dispute.invoice_id,
        title=title,
        details={"dispute_id": str(dispute.id), "dispute_ref": dispute.ref, "reason": reason}
        | details,
        assignee_role=Role.CONTROLLER,
    )
    s.add(task)
    await s.flush()
    return task.id


# ------------------------------------------------------------------ step 1
async def create_in_erp(
    sessions: async_sessionmaker[AsyncSession],
    open_erp: OpenErp,
    tenant_id: uuid.UUID,
    dispute_id: uuid.UUID,
) -> Step:
    """`created` / `existing` (our row already has its ERP id) / `refused` (the ERP said no:
    nothing was created) / `not_requested` (no live credit note: nothing to do). A
    temporary ERP error is raised: Temporal retries."""
    async with tenant_transaction(sessions, tenant_id) as s:
        note = await _live_note(s, dispute_id, lock=False)
        if note is None:
            return Step("not_requested")
        if note.status in CREATED or note.erp_id is not None:
            return Step("existing", str(note.id))
        if note.status is not CreditNoteStatus.REQUESTED:  # rejected e-invoice: a person's
            return Step("existing", str(note.id))
        invoice_erp_id = await s.scalar(select(Invoice.erp_id).where(Invoice.id == note.invoice_id))
        dto = CreditNoteDTO(str(invoice_erp_id), note.amount, note.reason)
        ref, note_id = note.erp_ref, note.id
        try:
            erp = await open_erp(s, tenant_id)
        except PermanentConnectorError as exc:
            return Step("refused", str(note_id), reason=str(exc))
    if erp is None:
        return Step("refused", str(note_id), reason="no ERP is connected")
    try:
        made = await erp.create_credit_note(dto, ref)
    except PermanentConnectorError as exc:
        return Step("refused", str(note_id), reason=str(exc))
    finally:
        await erp.aclose()
    async with tenant_transaction(sessions, tenant_id) as s:
        moved = (
            await s.execute(
                update(CreditNote)
                .where(CreditNote.id == note_id, CreditNote.status == CreditNoteStatus.REQUESTED)
                .values(
                    status=CreditNoteStatus.CREATED_IN_ERP,
                    erp_id=made.erp_id,
                    number=made.number or made.erp_id,
                    updated_at=func.now(),
                )
                .returning(CreditNote.id)
            )
        ).scalar_one_or_none()
        if moved is None:
            return Step("existing", str(note_id))
        await _log(
            s,
            tenant_id,
            "credit_note.created_in_erp",
            "credit_note",
            note_id,
            dispute_id=str(dispute_id),
            erp_ref=ref,
            erp_id=made.erp_id,
            number=made.number,
            created=made.created,  # False: the ERP already had it (a retry after a crash)
            amount=f"{dto.amount:.2f}",
        )
    return Step("created", str(note_id))


# ------------------------------------------------------------------ step 2
async def einvoice_mode(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, dispute_id: uuid.UUID
) -> Step:
    """`not_connected` (no active ASP connection: the e-invoice isn't tracked, said so in
    the audit log, the saga goes on) or `submitted` (the ERP sends the credit note to the
    tenant's ASP; the saga waits for the MLS status), or the status already recorded
    (`accepted` / `rejected`) when a retry comes after it.

    4.3: the mock ASP (`mock://asp`, `cashflow.einvoice`) handles **invoices only**: it never
    sends an MLS for a credit note, so a saga waiting for one would only wait 48 h for a
    task. It counts as `not_connected` here (audited as before). Wiring credit notes to the
    ASP (a 381 document, the webhook signalling this saga) is a follow-up (ADR-029)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        note = await _live_note(s, dispute_id)
        if note is None:
            raise LookupError(f"dispute {dispute_id} has no credit note")
        if note.status is CreditNoteStatus.ACCEPTED:
            return Step("accepted", str(note.id))
        if note.status is CreditNoteStatus.REJECTED:
            return Step("rejected", str(note.id))
        asp = await s.scalar(
            select(Connection.id).where(
                Connection.kind == ConnectionKind.ASP,
                Connection.status == ConnectionStatus.ACTIVE,
                Connection.config["url"].astext.is_distinct_from(INVOICES_ONLY_ASP),
            )
        )
        if asp is None:
            await _log(
                s,
                tenant_id,
                "credit_note.einvoice_not_connected",
                "credit_note",
                note.id,
                dispute_id=str(dispute_id),
            )
            return Step("not_connected", str(note.id))
        if note.status is CreditNoteStatus.CREATED_IN_ERP:
            note.status = CreditNoteStatus.E_INVOICE_SUBMITTED
            await s.flush()
            await _log(
                s,
                tenant_id,
                "credit_note.einvoice_submitted",
                "credit_note",
                note.id,
                dispute_id=str(dispute_id),
            )
        return Step("submitted", str(note.id))


async def record_einvoice(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    dispute_id: uuid.UUID,
    code: str,
    reason: str | None,
) -> Step:
    """The MLS status of the credit note's e-invoice: `AB`/`AP` → `accepted`; `RE` →
    `rejected` + an `einvoice_rejected` task (the dispute is not resolved). Any other code
    is refused (ValueError): MLS has exactly these three."""
    if code not in ("AB", "AP", "RE"):
        raise ValueError(f"not an MLS code: {code!r}")
    async with tenant_transaction(sessions, tenant_id) as s:
        note = await _live_note(s, dispute_id)
        dispute = await s.get(Dispute, dispute_id)
        if note is None or dispute is None:
            raise LookupError(f"dispute {dispute_id} has no credit note")
        if note.status in (CreditNoteStatus.ACCEPTED, CreditNoteStatus.REJECTED):
            return Step(note.status.value, str(note.id))
        accepted = code in MLS_ACCEPTED
        note.status = CreditNoteStatus.ACCEPTED if accepted else CreditNoteStatus.REJECTED
        note.mls_code = code
        await s.flush()
        details: dict[str, Any] = {
            "dispute_id": str(dispute_id),
            "mls_code": code,
            "reason": reason,
        }
        if not accepted:
            details["task_id"] = str(
                await _task(
                    s,
                    tenant_id,
                    dispute=dispute,
                    reason="einvoice_rejected",
                    kind=ArTaskKind.EINVOICE_REJECTED,
                    title=f"Fix credit note {note.number} in the ERP: its e-invoice was rejected",
                    credit_note_id=str(note.id),
                    erp_id=note.erp_id,
                    number=note.number,
                    mls_reason=reason,
                )
            )
        await _log(
            s,
            tenant_id,
            f"credit_note.einvoice_{note.status.value}",
            "credit_note",
            note.id,
            **details,
        )
        return Step(note.status.value, str(note.id))


async def einvoice_overdue(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, dispute_id: uuid.UUID
) -> Step:
    """No MLS status 48 h after the credit note was created: a person looks (the saga keeps
    waiting)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        dispute = await s.get(Dispute, dispute_id)
        note = await _live_note(s, dispute_id, lock=False)
        if dispute is None or note is None:
            raise LookupError(f"dispute {dispute_id} has no credit note")
        task_id = await _task(
            s,
            tenant_id,
            dispute=dispute,
            reason="einvoice_no_status",
            title=f"No e-invoice status for credit note {note.number} after 48 hours",
            credit_note_id=str(note.id),
            erp_id=note.erp_id,
        )
    return Step("overdue", str(note.id), reason=str(task_id))


# ------------------------------------------------------------------ step 3
async def resolve(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, dispute_id: uuid.UUID
) -> Step:
    """`approved → resolved` with the outcome and the credited amount; our copy of the
    invoice owes that much less (as the ERP's does; the next sync reads the ERP's value
    back); outbox `ar.credit_note.issued` + `ar.dispute.resolved`; audit. Already resolved →
    `unchanged`."""
    async with tenant_transaction(sessions, tenant_id) as s:
        d = (
            await s.execute(select(Dispute).where(Dispute.id == dispute_id).with_for_update())
        ).scalar_one_or_none()
        if d is None:
            raise LookupError(f"dispute {dispute_id} not found")
        note = await _live_note(s, dispute_id)
        if d.status is DisputeStatus.RESOLVED:
            return Step("unchanged", None if note is None else str(note.id))
        if d.status is not DisputeStatus.APPROVED or note is None or note.status not in CREATED:
            raise StateError(
                f"dispute {d.ref} can't be resolved: {d.status.value}, credit note "
                f"{'none' if note is None else note.status.value}"
            )
        outcome = (
            DisputeOutcome.CREDIT_NOTE
            if d.decided_action is DecidedAction.FULL_CREDIT
            else DisputeOutcome.PARTIAL_CREDIT
        )
        d.status, d.outcome = DisputeStatus.RESOLVED, outcome
        d.resolved_amount, d.resolved_on = note.amount, dt.datetime.now(UAE).date()
        invoice = (
            await s.execute(select(Invoice).where(Invoice.id == note.invoice_id).with_for_update())
        ).scalar_one()
        left = max(invoice.open_amount - note.amount, Decimal("0.00"))
        invoice.open_amount = left
        if invoice.status in (InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID):
            invoice.status = InvoiceStatus.CREDITED if left == 0 else InvoiceStatus.PARTIALLY_PAID
        await s.flush()
        issued = {
            "credit_note_id": str(note.id),
            "dispute_id": str(d.id),
            "invoice_id": str(invoice.id),
            "invoice_number": invoice.number,
            "amount": f"{note.amount:.2f}",
            "erp_id": note.erp_id,
            "number": note.number,
        }
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.credit_note.issued",
            aggregate_type="credit_note",
            aggregate_id=note.id,
            payload=issued,
        )
        resolved = {
            "dispute_id": str(d.id),
            "ref": d.ref,
            "outcome": outcome.value,
            "amount": f"{note.amount:.2f}",
            "invoice_number": invoice.number,
        }
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.dispute.resolved",
            aggregate_type="dispute",
            aggregate_id=d.id,
            payload=resolved,
        )
        await _log(s, tenant_id, "dispute.resolved", "dispute", d.id, **(resolved | issued))
    return Step("resolved", str(note.id))


# ------------------------------------------------------------------ step 4
async def _recipient(s: AsyncSession, d: Dispute) -> tuple[Contact | None, EmailMessage | None]:
    """The dispute email's sender when they are an allowlisted contact of THIS customer,
    else the customer's primary AR contact (AP, then billing, owner, other)."""
    email = await s.get(EmailMessage, d.source_email_id) if d.source_email_id else None
    contacts = (
        (
            await s.execute(
                select(Contact).where(Contact.customer_id == d.customer_id, Contact.is_allowlisted)
            )
        )
        .scalars()
        .all()
    )
    if email is not None and email.from_email:
        for c in contacts:
            if c.email == email.from_email.lower():
                return c, email
    ranked = sorted(
        (c for c in contacts if c.role in CONTACT_ORDER),
        key=lambda c: (CONTACT_ORDER[c.role], c.email),
    )
    return (ranked[0] if ranked else None), email


async def draft_reply(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, dispute_id: uuid.UUID
) -> Step:
    """The reply as a `draft` (`cashflow.disputes.reply`: a fixed template, no model):
    `drafted` / `existing` / `no_recipient` (no allowlisted contact: a task, no draft)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        d = await s.get(Dispute, dispute_id)
        note = await _live_note(s, dispute_id, lock=False)
        if d is None or note is None or note.number is None:
            raise LookupError(f"dispute {dispute_id} has no created credit note")
        found = await s.scalar(
            select(OutboundMessage.id).where(
                OutboundMessage.dispute_id == dispute_id,
                OutboundMessage.template == "credit_note_reply@v1",
            )
        )
        if found is not None:
            return Step("existing", str(note.id), str(found))
        contact, email = await _recipient(s, d)
        if contact is None:
            await _task(
                s,
                tenant_id,
                dispute=d,
                reason="no_recipient",
                title=f"No allowlisted contact to tell about credit note {note.number}",
                credit_note_id=str(note.id),
            )
            return Step("no_recipient", str(note.id))
        customer = await s.get(Customer, d.customer_id)
        seller = await s.scalar(select(Tenant.name))
        invoice_number = await s.scalar(select(Invoice.number).where(Invoice.id == note.invoice_id))
        if customer is None or seller is None or invoice_number is None:  # pragma: no cover
            raise LookupError(f"dispute {dispute_id}: customer, tenant or invoice is gone")
        language = reply_language(
            None if email is None or email.language is None else email.language.value,
            contact.preferred_language,
            customer.preferred_language,
        )
        rendered = render_reply(
            ReplyFacts(
                contact_name=contact.name,
                dispute_ref=d.ref,
                invoice_number=invoice_number,
                credit_note_number=note.number,
                amount=note.amount,
                seller_name=seller,
            ),
            language,
        )
        message = OutboundMessage(
            tenant_id=tenant_id,
            dispute_id=d.id,
            credit_note_id=note.id,
            to_contact_id=contact.id,
            to_email=contact.email,
            subject=rendered.subject,
            body=rendered.body,
            language=rendered.language,
            template=rendered.template,
            status=OutboundStatus.DRAFT,
        )
        s.add(message)
        await s.flush()
        facts = {
            "message_id": str(message.id),
            "dispute_id": str(d.id),
            "to": contact.email,
            "language": rendered.language.value,
            "template": rendered.template,
        }
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.outbound_message.drafted",
            aggregate_type="outbound_message",
            aggregate_id=message.id,
            payload=facts,
        )
        await _log(
            s, tenant_id, "outbound_message.drafted", "outbound_message", message.id, **facts
        )
    return Step("drafted", str(note.id), str(message.id))


async def message_status(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, message_id: uuid.UUID
) -> str:
    async with tenant_transaction(sessions, tenant_id) as s:
        status = await s.scalar(
            select(OutboundMessage.status).where(OutboundMessage.id == message_id)
        )
    if status is None:
        raise LookupError(f"outbound message {message_id} not found")
    return status.value


# ------------------------------------------------------------------ compensation
async def failed(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    dispute_id: uuid.UUID,
    stage: str,
    reason: str,
) -> Step:
    """The policy in the module docstring. `stage`: `create_refused`, `create_unknown`, or
    the later step that failed (`einvoice`, `resolve`, `draft`). Never reverses anything."""
    async with tenant_transaction(sessions, tenant_id) as s:
        d = (
            await s.execute(select(Dispute).where(Dispute.id == dispute_id).with_for_update())
        ).scalar_one_or_none()
        if d is None:
            raise LookupError(f"dispute {dispute_id} not found")
        note = await _live_note(s, dispute_id)
        details: dict[str, Any] = {"stage": stage, "error": reason[:500]}
        if note is not None:
            details |= {
                "credit_note_id": str(note.id),
                "erp_ref": note.erp_ref,
                "erp_id": note.erp_id,
                "number": note.number,
                "amount": f"{note.amount:.2f}",
            }
        if stage == "create_refused":
            if note is not None and note.status is CreditNoteStatus.REQUESTED:
                note.status = CreditNoteStatus.CANCELLED
            if d.status is DisputeStatus.APPROVED:
                d.status, d.decision_id = DisputeStatus.RECOMMENDED, uuid.uuid4()
                d.decided_action, d.decided_amount = None, None
            title = f"The ERP refused the credit note for {d.ref}: decide again"
            outcome = "back_to_recommended"
        else:
            if d.status is DisputeStatus.APPROVED:
                d.status = DisputeStatus.NEEDS_MANUAL_ACTION
            title = (
                f"Check the ERP for a credit note with reference {d.ref} and finish by hand"
                if stage == "create_unknown"
                else f"Finish dispute {d.ref} by hand: credit note {details.get('number')} "
                "exists in the ERP (never reversed automatically)"
            )
            outcome = "needs_manual_action"
        await s.flush()
        task_id = await _task(
            s, tenant_id, dispute=d, reason=f"saga_{stage}", title=title, **details
        )
        facts = {
            "dispute_id": str(d.id),
            "ref": d.ref,
            "status": d.status.value,
            "task_id": str(task_id),
        } | details
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.dispute.saga_failed",
            aggregate_type="dispute",
            aggregate_id=d.id,
            payload={k: v for k, v in facts.items() if k != "error"},
        )
        await _log(s, tenant_id, "dispute.saga_failed", "dispute", d.id, **facts)
    return Step(outcome, details.get("credit_note_id"), reason=str(task_id))
