"""E-invoice submissions and what an MLS status does (phase 4.3, ADR-029).

    xml, facts = await prepare(s, invoice_number, connection)       # build + check, no I/O
    document_id = await provider.submit(xml, document_number=...)   # outside any transaction
    await record_submission(s, ...)                                  # the row + audit + outbox
    outcome = await apply_mls(s, ..., mls)                           # the webhook's transaction

**Status precedence** (`transition`; MLS can arrive out of order and more than once):

| current \\ MLS | AB              | AP                 | RE                 |
|---------------|-----------------|--------------------|--------------------|
| submitted     | received        | accepted           | rejected           |
| received      | stale (kept)    | accepted           | rejected           |
| accepted      | stale           | repeat             | conflict (AP stays)|
| rejected      | stale           | conflict (RE stays)| repeat             |

The first final status (AP or RE) wins; a later contrary one is recorded and audited, never
applied (a person reads the audit). A resubmission is a new document (a new row).

**Effects of an applied status, all in the caller's transaction (ADR-006):**
- **AB**: the status only (audit).
- **AP**: `accepted`; audit; outbox `einvoice.accepted`; an earlier rejection's open task
  for the same invoice is closed. **The invoice is never marked paid** (AP ≠ payment).
- **RE**: `rejected` + the reason; **one** AR task per submission ("E-invoice rejected:
  <reason> — fix and resend <invoice>"); audit; outbox `einvoice.rejected`. The collections
  relay wakes the invoice's case; its `evaluate` pauses it (`einvoice_rejected`) while the
  invoice's latest **decided** submission is rejected (`collection_block`), and resumes it
  once a later one is accepted.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.audit import log as audit
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    EInvoiceStatus,
    EInvoiceVerdict,
    InvoiceStatus,
    Role,
)
from cashflow.db.models.cash import TenantBankAccount
from cashflow.db.models.customers import ArTask, Customer, Invoice, InvoiceLine
from cashflow.db.models.einvoice import EInvoiceStatusEvent, EInvoiceSubmission
from cashflow.db.models.integrations import Connection
from cashflow.einvoice import pint_ae
from cashflow.einvoice.mls import REASONS, MlsStatus
from cashflow.events.outbox import add_event

S = EInvoiceStatus
V = EInvoiceVerdict
FINAL = (S.ACCEPTED, S.REJECTED)
LIVE = (S.SUBMITTED, S.RECEIVED, S.ACCEPTED)  # a live submission blocks a new one
TASK_REASON = "invoice_einvoice_rejected"
SUBJECT = "einvoice_submission"
MAX_TITLE_REASON = 200

_BY_CODE = {"AB": S.RECEIVED, "AP": S.ACCEPTED, "RE": S.REJECTED}


class SubmitRefused(ValueError):
    """Our side won't submit (no such invoice, already live, invalid PINT AE: the reasons)."""


class UnknownDocument(LookupError):
    """No submission of this connection has that document id (yet: the ASP retries)."""


class DocumentMismatch(ValueError):
    """The MLS names another document than the webhook's `document_id`."""


def transition(current: EInvoiceStatus, code: str) -> tuple[EInvoiceStatus, EInvoiceVerdict]:
    """The precedence table above: (the status after this MLS, what the MLS did)."""
    incoming = _BY_CODE[code]
    if current in FINAL:
        if incoming is S.RECEIVED:
            return current, V.STALE
        return current, V.REPEAT if incoming is current else V.CONFLICT
    if incoming is S.RECEIVED and current is S.RECEIVED:
        return current, V.STALE
    return incoming, V.APPLIED


# ------------------------------------------------------------------ submitting
@dataclass(frozen=True, slots=True)
class Prepared:
    invoice_id: uuid.UUID
    number: str
    xml: bytes


async def prepare(s: AsyncSession, invoice_number: str, connection: Connection) -> Prepared:
    """Build our invoice's PINT AE document and check it against our own data (the buyer's
    TRN, the totals in cents...). Refused → `SubmitRefused` with every reason."""
    invoice = await s.scalar(select(Invoice).where(Invoice.number == invoice_number))
    if invoice is None:
        raise SubmitRefused(f"no invoice {invoice_number}")
    if invoice.status is InvoiceStatus.CANCELLED:
        raise SubmitRefused(f"{invoice_number} is cancelled")
    live = await s.scalar(
        select(EInvoiceSubmission.document_id).where(
            EInvoiceSubmission.invoice_id == invoice.id, EInvoiceSubmission.status.in_(LIVE)
        )
    )
    if live is not None:
        raise SubmitRefused(
            f"{invoice_number} already has a live e-invoice ({live}): resubmit only after a"
            " rejection"
        )
    customer = await s.get(Customer, invoice.customer_id)
    if customer is None:  # pragma: no cover - a composite FK keeps it
        raise SubmitRefused(f"{invoice_number} has no customer")
    lines = (
        await s.scalars(
            select(InvoiceLine)
            .where(InvoiceLine.invoice_id == invoice.id)
            .order_by(InvoiceLine.line_no)
        )
    ).all()
    iban = await s.scalar(select(TenantBankAccount.iban).order_by(TenantBankAccount.iban).limit(1))
    seller_trn = str(connection.config.get("seller_trn", ""))
    facts = pint_ae.InvoiceFacts(
        number=invoice.number,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        currency=invoice.currency,
        total=invoice.total_amount,
        seller_trn=seller_trn,
        seller_name=str(connection.config.get("seller_name", "")),
        buyer_trn=customer.trn,
        buyer_name=customer.name,
        iban=iban,
        lines=tuple(
            pint_ae.LineFacts(line.description, line.quantity, line.line_total) for line in lines
        ),
    )
    expected = pint_ae.Expected(
        number=invoice.number,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        seller_trn=seller_trn,
        buyer_trn=customer.trn,
        payable=invoice.total_amount,
    )
    try:
        xml = pint_ae.build_invoice_xml(facts)
        pint_ae.check(xml, expected)
    except pint_ae.InvalidEInvoice as exc:
        raise SubmitRefused(f"{invoice_number}: {exc}") from None
    return Prepared(invoice.id, invoice.number, xml)


async def record_submission(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    connection_id: uuid.UUID,
    prepared: Prepared,
    document_id: str,
    actor_id: uuid.UUID | None = None,
) -> uuid.UUID:
    row = EInvoiceSubmission(
        tenant_id=tenant_id,
        invoice_id=prepared.invoice_id,
        connection_id=connection_id,
        document_id=document_id,
        document_number=prepared.number,
        xml_sha256=hashlib.sha256(prepared.xml).hexdigest(),
    )
    s.add(row)
    await s.flush()
    facts = {
        "invoice_id": str(prepared.invoice_id),
        "invoice_number": prepared.number,
        "document_id": document_id,
    }
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.USER if actor_id else ActorType.SYSTEM,
        actor_id=actor_id,
        action="einvoice.submitted",
        subject_type=SUBJECT,
        subject_id=row.id,
        details=facts | {"bytes": len(prepared.xml)},
    )
    await add_event(
        s,
        tenant_id=tenant_id,
        event_type="einvoice.submitted",
        aggregate_type=SUBJECT,
        aggregate_id=row.id,
        payload=facts | {"submission_id": str(row.id)},
    )
    return row.id


# ------------------------------------------------------------------ an MLS status
@dataclass(frozen=True, slots=True)
class Applied:
    submission_id: uuid.UUID
    verdict: EInvoiceVerdict
    status: EInvoiceStatus
    task_id: uuid.UUID | None = None


async def _log(s: AsyncSession, row: EInvoiceSubmission, action: str, **details: Any) -> None:
    await audit.append(
        s,
        tenant_id=row.tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action=action,
        subject_type=SUBJECT,
        subject_id=row.id,
        details={"invoice_id": str(row.invoice_id), "invoice_number": row.document_number}
        | details,
    )


def reason_words(reason_code: str | None, reason_text: str | None) -> str:
    if reason_text:
        return reason_text
    if reason_code:
        return REASONS[reason_code]
    return "no reason given"


async def apply_mls(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    connection_id: uuid.UUID,
    document_id: str,
    webhook_id: str,
    mls: MlsStatus,
    now: dt.datetime,
) -> Applied:
    row = (
        await s.execute(
            select(EInvoiceSubmission)
            .where(
                EInvoiceSubmission.connection_id == connection_id,
                EInvoiceSubmission.document_id == document_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise UnknownDocument(document_id)
    if mls.document_ref not in (row.document_id, row.document_number):
        raise DocumentMismatch(document_id)
    status, verdict = transition(row.status, mls.code)
    s.add(
        EInvoiceStatusEvent(
            tenant_id=tenant_id,
            submission_id=row.id,
            webhook_id=webhook_id,
            mls_id=mls.mls_id[:200],
            mls_code=mls.code,
            reason_code=mls.reason_code,
            reason_text=mls.reason_text,
            issued_on=mls.issue_date,
            verdict=verdict.value,
        )
    )
    await s.flush()
    if verdict is not V.APPLIED:
        await _log(
            s,
            row,
            "einvoice.status_ignored",
            verdict=verdict.value,
            mls_code=mls.code,
            current=row.status.value,
            document_id=row.document_id,
        )
        return Applied(row.id, verdict, row.status)
    row.status, row.mls_code = status, mls.code
    payload = {
        "submission_id": str(row.id),
        "invoice_id": str(row.invoice_id),
        "invoice_number": row.document_number,
        "document_id": row.document_id,
    }
    task_id: uuid.UUID | None = None
    if status is S.RECEIVED:
        row.received_at = now
        await s.flush()
        await _log(s, row, "einvoice.received", document_id=row.document_id)
    elif status is S.ACCEPTED:
        row.decided_at = now
        await s.flush()
        closed = await _close_earlier_tasks(s, row)
        await _log(
            s,
            row,
            "einvoice.accepted",
            document_id=row.document_id,
            closed_tasks=[str(t) for t in closed],
        )
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="einvoice.accepted",
            aggregate_type=SUBJECT,
            aggregate_id=row.id,
            payload=payload,
        )
    else:
        row.decided_at = now
        row.reason_code = mls.reason_code
        row.reason_text = mls.reason_text
        await s.flush()
        task_id = await _rejection_task(s, row)
        await _log(
            s,
            row,
            "einvoice.rejected",
            document_id=row.document_id,
            reason_code=mls.reason_code,
            reason_text=mls.reason_text,
            task_id=str(task_id),
        )
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="einvoice.rejected",
            aggregate_type=SUBJECT,
            aggregate_id=row.id,
            payload=payload | {"reason_code": mls.reason_code, "reason_text": mls.reason_text},
        )
    return Applied(row.id, verdict, status, task_id)


async def _rejection_task(s: AsyncSession, row: EInvoiceSubmission) -> uuid.UUID:
    """One task per rejected submission (`task_id` on the row: a retry adds none)."""
    if row.task_id is not None:
        return row.task_id
    reason = reason_words(row.reason_code, row.reason_text)[:MAX_TITLE_REASON]
    task = ArTask(
        tenant_id=row.tenant_id,
        kind=ArTaskKind.EINVOICE_REJECTED,
        invoice_id=row.invoice_id,
        title=f"E-invoice rejected: {reason} — fix and resend {row.document_number}",
        details={
            "reason": TASK_REASON,
            "submission_id": str(row.id),
            "document_id": row.document_id,
            "invoice_number": row.document_number,
            "mls_code": "RE",
            "reason_code": row.reason_code,
            "reason_text": row.reason_text,
        },
        assignee_role=Role.ANALYST,
    )
    s.add(task)
    await s.flush()
    row.task_id = task.id
    await s.flush()
    return task.id


async def _close_earlier_tasks(s: AsyncSession, row: EInvoiceSubmission) -> list[uuid.UUID]:
    """An accepted resubmission ends the earlier rejections' open tasks for the invoice."""
    tasks = (
        await s.scalars(
            select(EInvoiceSubmission.task_id).where(
                EInvoiceSubmission.invoice_id == row.invoice_id,
                EInvoiceSubmission.id != row.id,
                EInvoiceSubmission.task_id.is_not(None),
            )
        )
    ).all()
    ids = [t for t in tasks if t is not None]
    if not ids:
        return []
    done = (
        await s.scalars(
            update(ArTask)
            .where(ArTask.id.in_(ids), ArTask.status == ArTaskStatus.OPEN)
            .values(status=ArTaskStatus.DONE)
            .returning(ArTask.id)
        )
    ).all()
    return list(done)


# ------------------------------------------------------------------ reading
@dataclass(frozen=True, slots=True)
class InvoiceEInvoice:
    status: EInvoiceStatus
    reason_code: str | None
    reason_text: str | None
    document_id: str

    @property
    def reason(self) -> str | None:
        """The ASP's reason, in words, when rejected (None otherwise)."""
        if self.status is not S.REJECTED:
            return None
        return reason_words(self.reason_code, self.reason_text)


async def latest_by_invoice(
    s: AsyncSession, invoice_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, InvoiceEInvoice]:
    """Each invoice's latest submission (the e-invoice status a person sees)."""
    if not invoice_ids:
        return {}
    rows = (
        await s.execute(
            select(EInvoiceSubmission)
            .where(EInvoiceSubmission.invoice_id.in_(invoice_ids))
            .order_by(
                EInvoiceSubmission.invoice_id,
                EInvoiceSubmission.created_at.desc(),
                EInvoiceSubmission.id.desc(),
            )
            .distinct(EInvoiceSubmission.invoice_id)
        )
    ).scalars()
    return {
        r.invoice_id: InvoiceEInvoice(r.status, r.reason_code, r.reason_text, r.document_id)
        for r in rows
    }


@dataclass(frozen=True, slots=True)
class Block:
    submission_id: uuid.UUID
    reason_code: str | None
    reason_text: str | None


async def collection_block(s: AsyncSession, invoice_id: uuid.UUID) -> Block | None:
    """The collections pause (4.1 rule 4): the invoice's latest **decided** submission is a
    rejection. A resubmission still waiting keeps the pause; an accepted one ends it."""
    row = (
        await s.execute(
            select(EInvoiceSubmission)
            .where(
                EInvoiceSubmission.invoice_id == invoice_id,
                EInvoiceSubmission.status.in_(FINAL),
            )
            .order_by(EInvoiceSubmission.created_at.desc(), EInvoiceSubmission.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None or row.status is not S.REJECTED:
        return None
    return Block(row.id, row.reason_code, row.reason_text)
