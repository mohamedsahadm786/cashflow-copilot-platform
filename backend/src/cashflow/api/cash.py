"""Invoices and the cash review queue (docs/BLUEPRINT.md section 11.2; phase 1.9).

GET  /api/v1/invoices?status=open&customer_id=…&after=…   every tenant role
GET  /api/v1/bank-lines?status=review&after=…              the review queue
GET  /api/v1/bank-lines/{id}                               the line, its proposals, its tasks
POST /api/v1/bank-lines/{id}/match                         analyst, controller: a manual match
GET  /api/v1/bank-lines/counts?from=…&to=…                 the number on each queue tab (1.10)
POST /api/v1/bank-statements?file_name=…                   upload a bank file, then match it (1.10)

Lists use a keyset cursor (`after` = the `next_after` of the previous page), at most 200 a
page. Amounts are strings with 2 decimals, never floats. Approving and rejecting a proposal
stay in `api/approvals.py`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api import idempotency
from cashflow.api.deps import Principal, TenantSession, rate_limit, require
from cashflow.api.problems import ProblemError
from cashflow.auth.approvals import ApproveView, approve_view, limit_for
from cashflow.auth.permissions import Permission
from cashflow.bankfiles import BankFileError
from cashflow.bankfiles.ingest import MAX_FILE_BYTES, ingest_bank_file
from cashflow.config import WorkflowsBackend
from cashflow.db.enums import (
    ActionType,
    ActorType,
    AllocationStatus,
    ApprovalSubject,
    ArTaskKind,
    BankLineStatus,
    Direction,
    EInvoiceStatus,
    InvoiceStatus,
    SalesHoldStatus,
)
from cashflow.db.models.cash import BankLine, BankStatement, PaymentAllocation
from cashflow.db.models.crm import SalesHold
from cashflow.db.models.customers import ArTask, Customer, Invoice
from cashflow.db.models.ledger import Approval
from cashflow.einvoice.service import InvoiceEInvoice, latest_by_invoice
from cashflow.invoices.settlement import (
    CreditRef,
    credited_total,
    credits_by_invoice,
    settlement,
)
from cashflow.matching.service import ApplyError, manual_match
from cashflow.observability import tracing
from cashflow.storage.objects import ObjectStore, S3ObjectStore, object_store_from_settings
from cashflow.workflows.runner import BankMatcher, InlineMatcher, MatchCounts, TemporalMatcher

router = APIRouter(prefix="/api/v1", tags=["cash"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Matcher = Annotated[Principal, Depends(require(Permission.UPLOAD_AND_MATCH))]
Limit = Annotated[int, Query(ge=1, le=200)]

ACTIVE = {AllocationStatus.PENDING_REVIEW, AllocationStatus.AWAITING_CONTROLLER}


def _money(x: Decimal) -> str:
    return f"{x:.2f}"


# ------------------------------------------------------------------ invoices


class InvoiceCreditNoteOut(BaseModel):
    number: str | None  # the ERP's credit note number; None until the ERP gave one
    amount: str
    dispute: str | None  # the dispute it resolved (D-2026-0001)


class InvoiceOut(BaseModel):
    id: uuid.UUID
    number: str
    customer_id: uuid.UUID
    customer_name: str
    issue_date: dt.date
    due_date: dt.date
    currency: str
    total_amount: str
    open_amount: str
    status: InvoiceStatus  # the stored lifecycle status (the `status` filter uses it)
    # P1-11: a credit note is not a payment. paid = total - open - credited; the settlement
    # status tells them apart (partially_credited, partially_paid_and_credited, ...).
    paid_amount: str
    credited_amount: str
    settlement_status: str
    credit_notes: list[InvoiceCreditNoteOut]
    # 4.0: the customer has an active sales hold (a large open CRM deal): reminders pause.
    sales_hold: bool = False
    # 4.3: the latest e-invoice submission's status (None = never submitted) and, when
    # rejected, the ASP's reason. Technical only: "accepted" never means paid.
    einvoice_status: EInvoiceStatus | None = None
    einvoice_reason: str | None = None


class InvoicePage(BaseModel):
    items: list[InvoiceOut]
    next_after: str | None


@router.get("/invoices", response_model=InvoicePage)
async def list_invoices(
    principal: Reader,
    session: TenantSession,
    status: InvoiceStatus | None = None,
    customer_id: uuid.UUID | None = None,
    after: Annotated[str | None, Query(max_length=64)] = None,
    limit: Limit = 50,
) -> InvoicePage:
    held = (
        select(SalesHold.id)
        .where(
            SalesHold.customer_id == Invoice.customer_id,
            SalesHold.status == SalesHoldStatus.ACTIVE,
        )
        .exists()
    )
    query = select(Invoice, Customer.name, held.label("held")).join(
        Customer, Customer.id == Invoice.customer_id
    )
    if status is not None:
        query = query.where(Invoice.status == status)
    if customer_id is not None:
        query = query.where(Invoice.customer_id == customer_id)
    if after is not None:
        query = query.where(Invoice.number > after)
    rows = (await session.execute(query.order_by(Invoice.number).limit(limit))).all()
    einvoices = await latest_by_invoice(session, [i.id for i, _, _ in rows])
    credits = await credits_by_invoice(session, [i.id for i, _, _ in rows])
    items = [
        _invoice_out(i, name, bool(on_hold), einvoices.get(i.id), credits.get(i.id, []))
        for i, name, on_hold in rows
    ]
    return InvoicePage(items=items, next_after=items[-1].number if len(items) == limit else None)


def _invoice_out(
    i: Invoice,
    name: str,
    on_hold: bool,
    e: InvoiceEInvoice | None,
    notes: list[CreditRef],
) -> InvoiceOut:
    credited = credited_total(notes)
    paid, settled = settlement(i.total_amount, i.open_amount, credited, i.status)
    return InvoiceOut(
        id=i.id,
        number=i.number,
        customer_id=i.customer_id,
        customer_name=name,
        issue_date=i.issue_date,
        due_date=i.due_date,
        currency=i.currency,
        total_amount=_money(i.total_amount),
        open_amount=_money(i.open_amount),
        status=i.status,
        paid_amount=_money(paid),
        credited_amount=_money(credited),
        settlement_status=settled,
        credit_notes=[
            InvoiceCreditNoteOut(number=c.number, amount=_money(c.amount), dispute=c.dispute)
            for c in notes
        ],
        sales_hold=on_hold,
        einvoice_status=e.status if e else None,
        einvoice_reason=e.reason if e else None,
    )


# ------------------------------------------------------------------ bank lines


class AllocationOut(BaseModel):
    invoice_id: uuid.UUID
    invoice_number: str
    customer_name: str
    amount: str
    invoice_open_amount: str


class ProposalOut(BaseModel):
    proposal_id: uuid.UUID
    status: AllocationStatus
    method: str
    confidence: str
    reason: str
    total: str
    allocations: list[AllocationOut]


class CandidateOut(BaseModel):
    invoice_id: uuid.UUID
    number: str
    open: str


class TaskOut(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    reason: str | None
    # What the AI step concluded when it proposed nothing (2.8), e.g. "not a customer payment".
    ai_reason: str | None = None
    candidates: list[CandidateOut]


class BankLineOut(BaseModel):
    id: uuid.UUID
    file_name: str
    line_no: int
    value_date: dt.date
    amount: str
    currency: str
    payer_name: str | None
    reference_text: str | None
    status: BankLineStatus
    unapplied_amount: str
    proposal: ProposalOut | None  # the one waiting for a decision, or the latest one


class BankLinePage(BaseModel):
    items: list[BankLineOut]
    next_after: str | None


class BankLineDetail(BankLineOut):
    proposals: list[ProposalOut]  # every proposal, newest first
    tasks: list[TaskOut]
    # About `proposal` while it waits for a decision, for the person asking (3.7b follow-up),
    # so the screen can hide or disable Approve. The approve endpoint stays the real guard.
    approved_step1_by_me: bool = False  # I gave step 1: a different person must finish
    approve_blocked_reason: str | None = None  # the engine would refuse my click (403)
    # Above every role's limit: approving makes a manual ERP task (rule 4), so the screen
    # offers "Hand over to the ERP" instead of "Approve". The highest limit, for the notice.
    above_every_limit: bool = False
    highest_approval_limit: str | None = None


async def _my_approve_state(
    session: AsyncSession, principal: Principal, proposal: ProposalOut | None
) -> tuple[bool, ApproveView]:
    if proposal is None or proposal.status not in ACTIVE:
        return False, ApproveView()
    final_step = proposal.status is AllocationStatus.AWAITING_CONTROLLER
    if final_step:
        step1_by = await session.scalar(
            select(Approval.user_id).where(
                Approval.subject_type == ApprovalSubject.PAYMENT_PROPOSAL,
                Approval.subject_id == proposal.proposal_id,
                Approval.step == 1,
            )
        )
        if step1_by == principal.user_id:
            return True, ApproveView()
    view = await approve_view(
        session,
        principal.role,
        ActionType.PAYMENT_ALLOCATION,
        Decimal(proposal.total),
        final_step=final_step,
    )
    return False, view


async def _proposals(
    session: AsyncSession, line_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[ProposalOut]]:
    rows = (
        await session.execute(
            select(PaymentAllocation, Invoice.number, Invoice.open_amount, Customer.name)
            .join(Invoice, Invoice.id == PaymentAllocation.invoice_id)
            .join(Customer, Customer.id == Invoice.customer_id)
            .where(PaymentAllocation.bank_line_id.in_(line_ids))
            .order_by(PaymentAllocation.created_at.desc(), Invoice.number)
        )
    ).all()
    grouped: dict[uuid.UUID, dict[uuid.UUID, list[tuple[PaymentAllocation, str, Decimal, str]]]]
    grouped = defaultdict(dict)
    for a, number, open_amount, name in rows:
        grouped[a.bank_line_id].setdefault(a.proposal_id, []).append((a, number, open_amount, name))
    out: dict[uuid.UUID, list[ProposalOut]] = {}
    for line_id, proposals in grouped.items():
        out[line_id] = [
            ProposalOut(
                proposal_id=pid,
                status=parts[0][0].status,
                method=parts[0][0].method,
                confidence=f"{parts[0][0].confidence}",
                reason=parts[0][0].reason,
                total=_money(sum((p[0].amount for p in parts), Decimal(0))),
                allocations=[
                    AllocationOut(
                        invoice_id=a.invoice_id,
                        invoice_number=number,
                        customer_name=name,
                        amount=_money(a.amount),
                        invoice_open_amount=_money(open_amount),
                    )
                    for a, number, open_amount, name in parts
                ],
            )
            for pid, parts in proposals.items()
        ]
    return out


def _current(proposals: list[ProposalOut]) -> ProposalOut | None:
    waiting = [p for p in proposals if p.status in ACTIVE]
    return waiting[0] if waiting else (proposals[0] if proposals else None)


def _line_out(line: BankLine, file_name: str, proposals: list[ProposalOut]) -> BankLineOut:
    return BankLineOut(
        id=line.id,
        file_name=file_name,
        line_no=line.line_no,
        value_date=line.value_date,
        amount=_money(line.amount),
        currency=line.currency,
        payer_name=line.payer_name,
        reference_text=line.reference_text,
        status=line.status,
        unapplied_amount=_money(line.unapplied_amount),
        proposal=_current(proposals),
    )


def _cursor(line: BankLineOut) -> str:
    return f"{line.value_date.isoformat()}_{line.id}"


def _parse_cursor(after: str) -> tuple[dt.date, uuid.UUID]:
    try:
        day, line_id = after.split("_", 1)
        return dt.date.fromisoformat(day), uuid.UUID(line_id)
    except ValueError:
        raise ProblemError("bad-cursor", "The cursor is not one this API gave out", 422) from None


@router.get("/bank-lines", response_model=BankLinePage)
async def list_bank_lines(
    principal: Reader,
    session: TenantSession,
    status: BankLineStatus | None = None,
    waiting_for: Annotated[Literal["me"] | None, Query()] = None,
    date_from: Annotated[dt.date | None, Query(alias="from")] = None,
    date_to: Annotated[dt.date | None, Query(alias="to")] = None,
    after: Annotated[str | None, Query(max_length=64)] = None,
    limit: Limit = 50,
) -> BankLinePage:
    """Payments (credit lines) oldest first. `status=review` is the review queue;
    `waiting_for=me` is the caller's approval inbox; `from`/`to` filter the value date (a
    bank statement gives a date, never a time)."""
    query = (
        select(BankLine, BankStatement.file_name)
        .join(BankStatement, BankStatement.id == BankLine.statement_id)
        .where(BankLine.direction == Direction.CREDIT, *_dates(date_from, date_to))
    )
    if status is not None:
        query = query.where(BankLine.status == status)
    if waiting_for == "me":
        query = query.where(BankLine.id.in_(await _my_inbox(session, principal)))
    if after is not None:
        day, line_id = _parse_cursor(after)
        query = query.where(
            or_(
                BankLine.value_date > day,
                and_(BankLine.value_date == day, BankLine.id > line_id),
            )
        )
    rows = (
        await session.execute(query.order_by(BankLine.value_date, BankLine.id).limit(limit))
    ).all()
    proposals = await _proposals(session, [line.id for line, _ in rows])
    items = [_line_out(line, name, proposals.get(line.id, [])) for line, name in rows]
    return BankLinePage(items=items, next_after=_cursor(items[-1]) if len(items) == limit else None)


# ------------------------------------------------------------------ the approval inbox


def _dates(date_from: dt.date | None, date_to: dt.date | None) -> list[ColumnElement[bool]]:
    if date_from and date_to and date_from > date_to:
        raise ProblemError("bad-date-range", "'from' is after 'to'", 422)
    out: list[ColumnElement[bool]] = []
    if date_from is not None:
        out.append(BankLine.value_date >= date_from)
    if date_to is not None:
        out.append(BankLine.value_date <= date_to)
    return out


async def _my_inbox(session: AsyncSession, principal: Principal) -> set[uuid.UUID]:
    """Lines whose proposal waits for *this* person's final approval (Doubt 44): step 1 is
    done (`awaiting_controller`), the amount is within my limit, and I'm neither the one who
    gave step 1 nor the one who made the match (maker-checker). Empty if my role has no
    payment limit."""
    limit = await limit_for(session, principal.role, ActionType.PAYMENT_ALLOCATION)
    if limit is None or limit.max_amount is None:
        return set()
    rows = (
        await session.execute(
            select(PaymentAllocation).where(
                PaymentAllocation.status == AllocationStatus.AWAITING_CONTROLLER
            )
        )
    ).scalars()
    proposals: dict[uuid.UUID, list[PaymentAllocation]] = defaultdict(list)
    for r in rows:
        proposals[r.proposal_id].append(r)
    if not proposals:
        return set()
    decided_by_me = set(
        (
            await session.scalars(
                select(Approval.subject_id).where(
                    Approval.subject_id.in_(list(proposals)), Approval.user_id == principal.user_id
                )
            )
        ).all()
    )
    me = str(principal.user_id)
    inbox = set()
    for pid, parts in proposals.items():
        made_by_me = any(c.get("by") == me for c in parts[0].citations if c.get("kind") == "manual")
        total = sum((a.amount for a in parts), Decimal(0))
        if pid not in decided_by_me and not made_by_me and total <= limit.max_amount:
            inbox.add(parts[0].bank_line_id)
    return inbox


class QueueCounts(BaseModel):
    """The number on each tab of the queue (for the same date range as the list)."""

    waiting_for_me: int
    review: int
    unmatched: int
    auto_applied: int
    applied: int


@router.get("/bank-lines/counts", response_model=QueueCounts)
async def count_bank_lines(
    principal: Reader,
    session: TenantSession,
    date_from: Annotated[dt.date | None, Query(alias="from")] = None,
    date_to: Annotated[dt.date | None, Query(alias="to")] = None,
) -> QueueCounts:
    dates = _dates(date_from, date_to)
    rows = await session.execute(
        select(BankLine.status, func.count())
        .where(BankLine.direction == Direction.CREDIT, *dates)
        .group_by(BankLine.status)
    )
    by_status: dict[BankLineStatus, int] = {status: n for status, n in rows}
    inbox = await _my_inbox(session, principal)
    mine = 0
    if inbox:
        mine = (
            await session.execute(select(func.count()).where(BankLine.id.in_(inbox), *dates))
        ).scalar_one()
    return QueueCounts(
        waiting_for_me=mine,
        review=by_status.get(BankLineStatus.REVIEW, 0),
        unmatched=by_status.get(BankLineStatus.UNMATCHED, 0),
        auto_applied=by_status.get(BankLineStatus.AUTO_APPLIED, 0),
        applied=by_status.get(BankLineStatus.APPLIED, 0),
    )


@router.get("/bank-lines/{line_id}", response_model=BankLineDetail)
async def get_bank_line(
    line_id: uuid.UUID, principal: Reader, session: TenantSession
) -> BankLineDetail:
    row = (
        await session.execute(
            select(BankLine, BankStatement.file_name)
            .join(BankStatement, BankStatement.id == BankLine.statement_id)
            .where(BankLine.id == line_id)
        )
    ).one_or_none()
    if row is None:  # another tenant's line looks exactly like a missing one (RLS)
        raise ProblemError("not-found", "Bank line not found", 404)
    line, file_name = row
    proposals = (await _proposals(session, [line.id])).get(line.id, [])
    tasks = (
        await session.scalars(
            select(ArTask)
            .where(
                ArTask.kind == ArTaskKind.UNMATCHED_CASH,
                ArTask.details["bank_line_id"].astext == str(line.id),
            )
            .order_by(ArTask.created_at.desc())
        )
    ).all()
    base = _line_out(line, file_name, proposals)
    step1_by_me, view = await _my_approve_state(session, principal, base.proposal)
    return BankLineDetail(
        **base.model_dump(),
        proposals=proposals,
        approved_step1_by_me=step1_by_me,
        approve_blocked_reason=view.blocked_reason,
        above_every_limit=view.above_every_limit,
        highest_approval_limit=None if view.highest_limit is None else _money(view.highest_limit),
        tasks=[
            TaskOut(
                id=t.id,
                title=t.title,
                status=t.status.value,
                reason=t.details.get("reason"),
                ai_reason=t.details.get("ai_reason"),
                candidates=[
                    CandidateOut(invoice_id=c["invoice_id"], number=c["number"], open=c["open"])
                    for c in t.details.get("candidates", [])
                ],
            )
            for t in tasks
        ],
    )


class ManualAllocation(BaseModel):
    invoice_id: uuid.UUID
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)


class MatchBody(BaseModel):
    allocations: list[ManualAllocation] = Field(min_length=1, max_length=50)
    comment: str | None = Field(default=None, max_length=2000)


class MatchResult(BaseModel):
    proposal_id: uuid.UUID
    status: AllocationStatus


@router.post("/bank-lines/{line_id}/match", response_model=MatchResult)
async def match_bank_line_by_hand(
    line_id: uuid.UUID,
    body: MatchBody,
    request: Request,
    principal: Matcher,
    session: TenantSession,
    key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> JSONResponse:
    """A person picks the invoices ("reassign"). It becomes a new proposal that another
    person approves under the normal limits (maker-checker); no money moves here."""
    key = idempotency.check_key(key)
    req_hash = idempotency.request_hash("POST", request.url.path, body.model_dump(mode="json"))
    stored = await idempotency.lookup(session, principal.user_id, key, req_hash)
    if stored is not None:
        return JSONResponse(
            stored.body, status_code=stored.status, headers={"Idempotent-Replayed": "true"}
        )
    try:
        proposal_id = await manual_match(
            session,
            principal.tenant_id,
            line_id,
            [(a.invoice_id, a.amount) for a in body.allocations],
            user_id=principal.user_id,
            comment=body.comment,
        )
    except ApplyError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
    payload = MatchResult(
        proposal_id=proposal_id, status=AllocationStatus.PENDING_REVIEW
    ).model_dump(mode="json")
    await idempotency.store(
        session, principal.tenant_id, principal.user_id, key, req_hash, 200, payload
    )
    return JSONResponse(payload)


# ------------------------------------------------------------------ uploading a bank file


class UploadResult(BaseModel):
    statement_id: uuid.UUID
    created: bool  # False = this exact file was already loaded: nothing changed
    format: str
    line_count: int
    credit_count: int
    auto_applied: int
    review: int
    unmatched: int
    # "running": the workflow didn't answer within 20 s; the counts come later (the queue)
    matching: Literal["done", "running"] = "done"
    workflow_id: str | None = None  # BankStatementIngest, when WORKFLOWS_BACKEND=temporal


Uploader = Annotated[Principal, Depends(require(Permission.UPLOAD_AND_MATCH))]


def _store(request: Request) -> ObjectStore:
    """The S3/RustFS store, made on first use (creating a boto3 client needs no network)."""
    store: ObjectStore | None = getattr(request.app.state, "object_store", None)
    if store is None:
        store = request.app.state.object_store = object_store_from_settings(
            request.app.state.settings
        )
    return store


async def _matcher(request: Request) -> BankMatcher:
    """Inline in this request, or the `BankStatementIngest` workflow (WORKFLOWS_BACKEND).
    The Temporal client is made on first use and kept for the life of the app."""
    settings = request.app.state.settings
    if settings.workflows_backend is not WorkflowsBackend.TEMPORAL:
        return InlineMatcher(request.app.state.sessionmaker)
    matcher: BankMatcher | None = getattr(request.app.state, "temporal_matcher", None)
    if matcher is None:
        from temporalio.client import Client  # only the temporal backend needs it

        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        matcher = request.app.state.temporal_matcher = TemporalMatcher(client)
    return matcher


@router.post(
    "/bank-statements",
    response_model=UploadResult,
    dependencies=[Depends(rate_limit(lambda r: r.upload, per="tenant"))],  # A3: 30/h per tenant
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_bank_statement(
    request: Request,
    principal: Uploader,
    file_name: Annotated[str, Query(min_length=1, max_length=255, pattern=r"^[^/\\\x00]+$")],
) -> UploadResult:
    """Upload one bank file (MT940, camt.053 or the bank's CSV) as the raw request body, then
    match its new payments: in this request, or (WORKFLOWS_BACKEND=temporal) through the
    `BankStatementIngest` workflow, the same path as the SFTP poll (2.3b).

    The body is the file itself (`Content-Type: application/octet-stream`), not a multipart
    form: no form parser to trust, and the 10 MB limit is checked while reading, before
    anything is parsed. The same file twice is loaded once (`created: false`)."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_FILE_BYTES:
            raise ProblemError(
                "file-too-large",
                "The file is larger than 10 MB",
                413,
                detail=f"limit {MAX_FILE_BYTES} bytes",
            )
    store = _store(request)
    if isinstance(store, S3ObjectStore):
        await store.ensure_bucket()
    sessions = request.app.state.sessionmaker
    try:
        result = await ingest_bank_file(
            sessions,
            store,
            tenant_id=principal.tenant_id,
            file_name=file_name,
            data=bytes(data),
            actor_type=ActorType.USER,
            actor_id=principal.user_id,
        )
    except BankFileError as exc:
        raise ProblemError(
            "bad-bank-file", "The bank file was refused", 422, detail=str(exc)
        ) from None
    counts = (
        await (await _matcher(request)).match(principal.tenant_id, result)
        if result.created
        else MatchCounts("done")
    )
    return UploadResult(
        statement_id=result.statement_id,
        created=result.created,
        format=result.format.value,
        line_count=result.line_count,
        credit_count=result.credit_count,
        auto_applied=counts.auto_applied,
        review=counts.review,
        unmatched=counts.unmatched,
        matching=counts.matching,
        workflow_id=counts.workflow_id,
    )
