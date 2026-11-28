"""Disputes, their decisions and their outbound messages (BLUEPRINT 11.2; phase 3.7).

GET  /api/v1/disputes?status=…&after=…          every tenant role; newest first, keyset paged
GET  /api/v1/disputes/{id}                      the recommendation, its evidence, the
                                                decisions, the credit note, the messages
POST /api/v1/disputes/{id}/approve              analyst, controller (credit-note limits);
                                                optional `modify` {action, amount}
POST /api/v1/disputes/{id}/reject               → closed_no_action
GET  /api/v1/outbound-messages/{id}             every tenant role
POST /api/v1/outbound-messages/{id}             correct a draft's subject/body (the editor
                                                can't then approve it: maker-checker)
POST /api/v1/outbound-messages/{id}/approve     outbound-message limit row needed
POST /api/v1/outbound-messages/{id}/reject      → discarded

Decisions need an `Idempotency-Key` (as `/proposals/{id}/approve`): a retried click gets the
stored answer. The rules are enforced here and in `cashflow.disputes.decisions` /
`cashflow.mail.outbound`, never only in the UI. Evidence excerpts are our own records only
(contract text, structured fields: `dispute_evidence` never holds email text). Amounts are
strings with 2 decimals.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api import idempotency
from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.auth.approvals import ApprovalError, Approver, ApproveView, approve_view
from cashflow.auth.permissions import Permission
from cashflow.db.enums import (
    ActionType,
    ApprovalSubject,
    CreditNoteStatus,
    DecidedAction,
    DisputeStatus,
    OutboundStatus,
)
from cashflow.db.models.actions import CreditNote, OutboundMessage
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.ledger import Approval, AuditLog
from cashflow.db.models.search import Dispute, DisputeEvidence
from cashflow.disputes import decisions
from cashflow.mail import outbound

router = APIRouter(prefix="/api/v1", tags=["disputes"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Decider = Annotated[Principal, Depends(require(Permission.APPROVE))]
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=200)]


def _money(x: Decimal | None) -> str | None:
    return None if x is None else f"{x:.2f}"


# ------------------------------------------------------------------ shapes
class DisputeOut(BaseModel):
    id: uuid.UUID
    ref: str
    customer_id: uuid.UUID
    customer_name: str
    invoice_number: str | None
    claim_type: str
    claimed_amount: str | None
    status: DisputeStatus
    outcome: str | None
    resolved_amount: str | None
    recommended_action: str | None
    recommended_amount: str | None
    escalation_required: bool | None
    needs_role: str | None
    opened_on: dt.date
    resolved_on: dt.date | None


class DisputePage(BaseModel):
    items: list[DisputeOut]
    next_after: uuid.UUID | None


class RecommendationOut(BaseModel):
    action: str
    amount: str | None
    rationale: str
    claims: list[dict[str, Any]]
    stop_reason: str
    validation_errors: list[str]
    escalation_required: bool
    needs_role: str | None
    above_every_limit: bool


class EvidenceOut(BaseModel):
    id: uuid.UUID
    handle: str
    kind: str
    ref: str
    excerpt: str  # from our own records only (contract text, structured fields)


class ApprovalOut(BaseModel):
    user_id: uuid.UUID
    role: str
    decision: str
    step: int
    is_final: bool
    amount: str | None
    comment: str | None
    created_at: dt.datetime


class CreditNoteOut(BaseModel):
    id: uuid.UUID
    status: CreditNoteStatus
    amount: str
    reason: str
    erp_ref: str
    erp_id: str | None
    number: str | None
    mls_code: str | None


class MessageOut(BaseModel):
    id: uuid.UUID
    dispute_id: uuid.UUID
    to_email: str
    subject: str
    body: str
    language: str
    template: str
    status: OutboundStatus
    approved_by: uuid.UUID | None
    edited_by: uuid.UUID | None
    sent_at: dt.datetime | None
    blocked_reason: str | None


class DisputeDetail(DisputeOut):
    decided_action: str | None
    decided_amount: str | None
    recommendation: RecommendationOut | None
    evidence: list[EvidenceOut]
    approvals: list[ApprovalOut]
    credit_note: CreditNoteOut | None
    messages: list[MessageOut]
    # For the person asking (3.7b follow-up), so a screen can hide or disable Approve; the
    # approve endpoint stays the real guard. At step 1 these judge approving the
    # recommendation as it is (a modified amount is judged when it's sent); at step 2, the
    # amount decided at step 1.
    approved_step1_by_me: bool = False  # I gave step 1 of this round: someone else finishes
    approve_blocked_reason: str | None = None  # the engine would refuse my click (403)
    # Above every role's limit: approving makes a manual ERP task (rule 4), not a credit
    # note. The highest limit, for the screen's notice.
    above_every_limit: bool = False
    highest_approval_limit: str | None = None


async def _my_approve_state(
    session: AsyncSession, principal: Principal, d: Dispute, approvals: Sequence[Approval]
) -> tuple[bool, ApproveView]:
    final_step = d.status is DisputeStatus.AWAITING_CONTROLLER
    if final_step:
        mine = any(
            a.subject_id == d.decision_id and a.step == 1 and a.user_id == principal.user_id
            for a in approvals
        )
        if mine:
            return True, ApproveView()
    elif d.status is not DisputeStatus.RECOMMENDED:
        return False, ApproveView()
    amount = d.decided_amount if final_step else d.recommended_amount
    view = await approve_view(
        session, principal.role, ActionType.CREDIT_NOTE, amount, final_step=final_step
    )
    return False, view


class ModifyIn(BaseModel):
    action: DecidedAction
    amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)


class DisputeDecisionIn(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)
    modify: ModifyIn | None = None


class CommentIn(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class MessageEditIn(BaseModel):
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=20000)


class DisputeDecisionOut(BaseModel):
    """The engine's answer (`Result.as_json`), plus the dispute's side for a dispute."""

    outcome: str  # approved | awaiting_controller | rejected | needs_manual_action
    subject_type: str
    subject_id: str
    amount: str | None
    approval_id: str | None
    step: int | None
    is_final: bool
    needs_role: str | None
    task_id: str | None
    dual_approval: bool = False  # step 1 only because of the tenant's two-person rule (3.7b)
    dispute_status: str | None = None
    action: str | None = None
    decided_amount: str | None = None
    credit_note_id: str | None = None


# ------------------------------------------------------------------ reading
def _row(d: Dispute, customer_name: str, invoice_number: str | None) -> dict[str, Any]:
    rec = d.recommendation or {}
    return {
        "id": d.id,
        "ref": d.ref,
        "customer_id": d.customer_id,
        "customer_name": customer_name,
        "invoice_number": invoice_number,
        "claim_type": d.claim_type.value,
        "claimed_amount": _money(d.claimed_amount),
        "status": d.status,
        "outcome": None if d.outcome is None else d.outcome.value,
        "resolved_amount": _money(d.resolved_amount),
        "recommended_action": rec.get("action"),
        "recommended_amount": _money(d.recommended_amount),
        "escalation_required": rec.get("escalation_required"),
        "needs_role": rec.get("needs_role"),
        "opened_on": d.opened_on,
        "resolved_on": d.resolved_on,
    }


def _base_query() -> Any:
    return (
        select(Dispute, Customer.name, Invoice.number)
        .join(Customer, Customer.id == Dispute.customer_id)
        .outerjoin(Invoice, Invoice.id == Dispute.invoice_id)
    )


@router.get("/disputes", response_model=DisputePage)
async def list_disputes(
    principal: Reader,
    session: TenantSession,
    status: DisputeStatus | None = None,
    after: uuid.UUID | None = None,
    limit: Limit = 50,
) -> DisputePage:
    query = _base_query()
    if status is not None:
        query = query.where(Dispute.status == status)
    if after is not None:
        query = query.where(Dispute.id < after)  # uuidv7: newest first by id
    rows = (await session.execute(query.order_by(Dispute.id.desc()).limit(limit))).all()
    items = [DisputeOut(**_row(d, name, number)) for d, name, number in rows]
    return DisputePage(items=items, next_after=items[-1].id if len(items) == limit else None)


def _message(m: OutboundMessage) -> MessageOut:
    return MessageOut(
        id=m.id,
        dispute_id=m.dispute_id,
        to_email=m.to_email,
        subject=m.subject,
        body=m.body,
        language=m.language.value,
        template=m.template,
        status=m.status,
        approved_by=m.approved_by,
        edited_by=m.edited_by,
        sent_at=m.sent_at,
        blocked_reason=m.blocked_reason,
    )


async def _decision_ids(session: AsyncSession, d: Dispute) -> list[uuid.UUID]:
    """Every round's decision id: the current one and those named by earlier decisions."""
    rows = await session.scalars(
        select(AuditLog.details["decision_id"].astext).where(
            AuditLog.subject_id == d.id, AuditLog.action == "dispute.decided"
        )
    )
    return sorted({d.decision_id, *(uuid.UUID(x) for x in rows if x)})


@router.get("/disputes/{dispute_id}", response_model=DisputeDetail)
async def get_dispute(
    dispute_id: uuid.UUID, principal: Reader, session: TenantSession
) -> DisputeDetail:
    found = (await session.execute(_base_query().where(Dispute.id == dispute_id))).one_or_none()
    if found is None:
        raise ProblemError("not-found", "No such dispute", 404)
    d, name, number = found
    rec = d.recommendation
    handles = [e.get("row_id") for e in (rec or {}).get("evidence", [])]
    evidence_q = select(DisputeEvidence).where(DisputeEvidence.dispute_id == d.id)
    if handles:
        evidence_q = evidence_q.where(DisputeEvidence.id.in_([uuid.UUID(h) for h in handles if h]))
    evidence = (await session.scalars(evidence_q.order_by(DisputeEvidence.created_at))).all()
    approvals = (
        await session.scalars(
            select(Approval)
            .where(
                Approval.subject_type == ApprovalSubject.CREDIT_NOTE,
                Approval.subject_id.in_(await _decision_ids(session, d)),
            )
            .order_by(Approval.created_at)
        )
    ).all()
    note = (
        await session.scalars(
            select(CreditNote)
            .where(CreditNote.dispute_id == d.id)
            .order_by(CreditNote.created_at.desc())
            .limit(1)
        )
    ).first()
    messages = (
        await session.scalars(
            select(OutboundMessage)
            .where(OutboundMessage.dispute_id == d.id)
            .order_by(OutboundMessage.created_at)
        )
    ).all()
    step1_by_me, view = await _my_approve_state(session, principal, d, approvals)
    return DisputeDetail(
        **_row(d, name, number),
        approved_step1_by_me=step1_by_me,
        approve_blocked_reason=view.blocked_reason,
        above_every_limit=view.above_every_limit,
        highest_approval_limit=_money(view.highest_limit),
        decided_action=None if d.decided_action is None else d.decided_action.value,
        decided_amount=_money(d.decided_amount),
        recommendation=None
        if rec is None
        else RecommendationOut(
            action=rec["action"],
            amount=rec.get("amount"),
            rationale=rec.get("rationale", ""),
            claims=rec.get("claims", []),
            stop_reason=rec.get("stop_reason", ""),
            validation_errors=rec.get("validation_errors", []),
            escalation_required=bool(rec.get("escalation_required")),
            needs_role=rec.get("needs_role"),
            above_every_limit=bool(rec.get("above_every_limit")),
        ),
        evidence=[
            EvidenceOut(id=e.id, handle=e.handle, kind=e.kind.value, ref=e.ref, excerpt=e.excerpt)
            for e in evidence
        ],
        approvals=[
            ApprovalOut(
                user_id=a.user_id,
                role=a.role.value,
                decision=a.decision.value,
                step=a.step,
                is_final=a.is_final,
                amount=_money(a.amount),
                comment=a.comment,
                created_at=a.created_at,
            )
            for a in approvals
        ],
        credit_note=None
        if note is None
        else CreditNoteOut(
            id=note.id,
            status=note.status,
            amount=f"{note.amount:.2f}",
            reason=note.reason,
            erp_ref=note.erp_ref,
            erp_id=note.erp_id,
            number=note.number,
            mls_code=note.mls_code,
        ),
        messages=[_message(m) for m in messages],
    )


# ------------------------------------------------------------------ deciding
async def _idempotent(
    request: Request,
    principal: Principal,
    session: AsyncSession,
    key: str | None,
    body: BaseModel,
    work: Callable[[Approver], Awaitable[dict[str, Any]]],
) -> JSONResponse:
    key = idempotency.check_key(key)
    req_hash = idempotency.request_hash("POST", request.url.path, body.model_dump(mode="json"))
    stored = await idempotency.lookup(session, principal.user_id, key, req_hash)
    if stored is not None:
        return JSONResponse(
            stored.body, status_code=stored.status, headers={"Idempotent-Replayed": "true"}
        )
    who = Approver(user_id=principal.user_id, tenant_id=principal.tenant_id, role=principal.role)
    try:
        payload = await work(who)
    except ApprovalError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
    await idempotency.store(
        session, principal.tenant_id, principal.user_id, key, req_hash, 200, payload
    )
    return JSONResponse(payload)


@router.post("/disputes/{dispute_id}/approve", response_model=DisputeDecisionOut)
async def approve_dispute(
    dispute_id: uuid.UUID,
    request: Request,
    principal: Decider,
    session: TenantSession,
    key: IdemKey = None,
    body: DisputeDecisionIn | None = None,
) -> JSONResponse:
    body = body or DisputeDecisionIn()
    modify = (
        None if body.modify is None else decisions.Modify(body.modify.action, body.modify.amount)
    )

    async def work(who: Approver) -> dict[str, Any]:
        done = await decisions.approve_dispute(
            session, who, dispute_id, modify=modify, comment=body.comment
        )
        return done.as_json()

    return await _idempotent(request, principal, session, key, body, work)


@router.post("/disputes/{dispute_id}/reject", response_model=DisputeDecisionOut)
async def reject_dispute(
    dispute_id: uuid.UUID,
    request: Request,
    principal: Decider,
    session: TenantSession,
    key: IdemKey = None,
    body: CommentIn | None = None,
) -> JSONResponse:
    body = body or CommentIn()

    async def work(who: Approver) -> dict[str, Any]:
        done = await decisions.reject_dispute(session, who, dispute_id, comment=body.comment)
        return done.as_json()

    return await _idempotent(request, principal, session, key, body, work)


# ------------------------------------------------------------------ outbound messages
async def _get_message(session: AsyncSession, message_id: uuid.UUID) -> OutboundMessage:
    m = await session.get(OutboundMessage, message_id)
    if m is None:
        raise ProblemError("not-found", "No such message", 404)
    return m


@router.get("/outbound-messages/{message_id}", response_model=MessageOut)
async def get_message(
    message_id: uuid.UUID, principal: Reader, session: TenantSession
) -> MessageOut:
    return _message(await _get_message(session, message_id))


@router.post("/outbound-messages/{message_id}", response_model=MessageOut)
async def edit_message(
    message_id: uuid.UUID, body: MessageEditIn, principal: Decider, session: TenantSession
) -> MessageOut:
    who = Approver(user_id=principal.user_id, tenant_id=principal.tenant_id, role=principal.role)
    try:
        m = await outbound.edit_message(
            session, who, message_id, subject=body.subject, body=body.body
        )
    except ApprovalError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
    return _message(m)


@router.post("/outbound-messages/{message_id}/approve", response_model=DisputeDecisionOut)
async def approve_message(
    message_id: uuid.UUID,
    request: Request,
    principal: Decider,
    session: TenantSession,
    key: IdemKey = None,
    body: CommentIn | None = None,
) -> JSONResponse:
    body = body or CommentIn()

    async def work(who: Approver) -> dict[str, Any]:
        return (await outbound.approve_message(session, who, message_id, body.comment)).as_json()

    return await _idempotent(request, principal, session, key, body, work)


@router.post("/outbound-messages/{message_id}/reject", response_model=DisputeDecisionOut)
async def reject_message(
    message_id: uuid.UUID,
    request: Request,
    principal: Decider,
    session: TenantSession,
    key: IdemKey = None,
    body: CommentIn | None = None,
) -> JSONResponse:
    body = body or CommentIn()

    async def work(who: Approver) -> dict[str, Any]:
        return (await outbound.reject_message(session, who, message_id, body.comment)).as_json()

    return await _idempotent(request, principal, session, key, body, work)
