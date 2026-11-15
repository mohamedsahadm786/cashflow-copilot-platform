"""Invoices and the cash review queue (docs/BLUEPRINT.md section 11.2; phase 1.9).

GET  /api/v1/invoices?status=open&customer_id=…&after=…   every tenant role
GET  /api/v1/bank-lines?status=review&after=…              the review queue
GET  /api/v1/bank-lines/{id}                               the line, its proposals, its tasks
POST /api/v1/bank-lines/{id}/match                         analyst, controller: a manual match

Lists use a keyset cursor (`after` = the `next_after` of the previous page), at most 200 a
page. Amounts are strings with 2 decimals, never floats. Approving and rejecting a proposal
stay in `api/approvals.py`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api import idempotency
from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission
from cashflow.db.enums import AllocationStatus, ArTaskKind, BankLineStatus, Direction, InvoiceStatus
from cashflow.db.models.cash import BankLine, BankStatement, PaymentAllocation
from cashflow.db.models.customers import ArTask, Customer, Invoice
from cashflow.matching.service import ApplyError, manual_match

router = APIRouter(prefix="/api/v1", tags=["cash"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Matcher = Annotated[Principal, Depends(require(Permission.UPLOAD_AND_MATCH))]
Limit = Annotated[int, Query(ge=1, le=200)]

ACTIVE = {AllocationStatus.PENDING_REVIEW, AllocationStatus.AWAITING_CONTROLLER}


def _money(x: Decimal) -> str:
    return f"{x:.2f}"


# ------------------------------------------------------------------ invoices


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
    status: InvoiceStatus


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
    query = select(Invoice, Customer.name).join(Customer, Customer.id == Invoice.customer_id)
    if status is not None:
        query = query.where(Invoice.status == status)
    if customer_id is not None:
        query = query.where(Invoice.customer_id == customer_id)
    if after is not None:
        query = query.where(Invoice.number > after)
    rows = (await session.execute(query.order_by(Invoice.number).limit(limit))).all()
    items = [
        InvoiceOut(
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
        )
        for i, name in rows
    ]
    return InvoicePage(items=items, next_after=items[-1].number if len(items) == limit else None)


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
    after: Annotated[str | None, Query(max_length=64)] = None,
    limit: Limit = 50,
) -> BankLinePage:
    """Payments (credit lines) oldest first. `status=review` is the review queue."""
    query = (
        select(BankLine, BankStatement.file_name)
        .join(BankStatement, BankStatement.id == BankLine.statement_id)
        .where(BankLine.direction == Direction.CREDIT)
    )
    if status is not None:
        query = query.where(BankLine.status == status)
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
    return BankLineDetail(
        **base.model_dump(),
        proposals=proposals,
        tasks=[
            TaskOut(
                id=t.id,
                title=t.title,
                status=t.status.value,
                reason=t.details.get("reason"),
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
