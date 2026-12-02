"""Disputes, their decisions and their outbound messages (BLUEPRINT 11.2; phase 3.7).

GET  /api/v1/disputes?status=…&after=…          every tenant role; newest first, keyset paged
GET  /api/v1/disputes/{id}                      the recommendation, its evidence cards, the
                                                checked facts, the decisions, the credit
                                                note, the messages
POST /api/v1/disputes/{id}/approve              analyst, controller (credit-note limits);
                                                optional `modify` {action, amount}
POST /api/v1/disputes/{id}/reject               → closed_no_action
GET  /api/v1/outbound-messages/{id}             every tenant role
POST /api/v1/outbound-messages/{id}             correct a draft's subject/body (the editor
                                                can't then approve it: maker-checker)
POST /api/v1/outbound-messages/{id}/approve     outbound-message limit row needed
POST /api/v1/outbound-messages/{id}/reject      → discarded

**3.9, the dispute screen**: the detail adds the email's checked facts (the agent view,
`EmailFactsForAgents`: never the email's text; the original has its own audited endpoint,
`GET /api/v1/emails/{id}/original`), one card per evidence row (a clause's document, section
title and pages from the PageIndex tree; the other kinds' structured fields), the claims
with their `evidence_id`, the invoice's open amount today (the Modify form's hint), and per
message what my Approve click would meet (`approve_blocked_reason`: I edited it, or my role
has no outbound-message right). The screen only reflects these; the endpoints stay the guard.

**Demo 4 (2 Dec 2026)**: a message also says what my **Reject** would meet
(`reject_blocked_reason`: an analyst can't decide a final notice, 4.1), and an edited draft
carries the text as drafted (`original_subject` / `original_body`, for the approver's
before/after diff) and what the edit broke (`edit_issues`: the same code checks as a draft,
`cashflow.collections.edit_checks`); approving it is refused (422 `edit-fails-checks`) until
they pass.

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
from cashflow.auth.approvals import (
    ApprovalError,
    Approver,
    ApproveView,
    approve_view,
    limit_for,
    message_roles,
    role_refusal,
)
from cashflow.auth.permissions import Permission, has_permission
from cashflow.collections.checks import Issue
from cashflow.collections.edit_checks import edit_issues, issues_text
from cashflow.db.enums import (
    ActionType,
    ApprovalSubject,
    CreditNoteStatus,
    DecidedAction,
    DisputeStatus,
    OutboundStatus,
)
from cashflow.db.models.access import User
from cashflow.db.models.actions import CreditNote, OutboundMessage
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.ledger import Approval, AuditLog
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute, DisputeEvidence
from cashflow.disputes import decisions
from cashflow.disputes.case import attachment_counts
from cashflow.disputes.screen import ClauseCard, clause_cards, structured_fields
from cashflow.mail import outbound
from cashflow.mail.extract import agent_view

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
    claims: list[ClaimOut]
    stop_reason: str
    validation_errors: list[str]
    escalation_required: bool
    needs_role: str | None
    above_every_limit: bool
    model: str | None = None
    tool_calls: int = 0


class ClaimOut(BaseModel):
    text: str
    evidence_id: str  # the handle (E1) of one evidence card of this run
    evidence_row_id: uuid.UUID | None = None


class ClauseCardOut(BaseModel):
    """A contract or policy section: a trusted tenant document, never an email."""

    document_id: uuid.UUID | None
    document_title: str
    section_no: str
    section_title: str | None  # None: the section is no longer in the document's tree
    page_start: int | None
    page_end: int | None
    text: str  # what the agent was shown (the document's own words, capped at 2,000)


class EvidenceOut(BaseModel):
    id: uuid.UUID
    handle: str
    kind: str
    tool: str
    ref: str
    excerpt: str  # from our own records only (contract text, structured fields)
    score: str | None
    cited: bool  # a claim of the recommendation cites it
    clause: ClauseCardOut | None  # kind = clause
    fields: dict[str, Any] | None  # the other kinds: the tool's structured fields


class DisputeFactsOut(BaseModel):
    """The checked facts of the email that opened the dispute: the agent view only
    (`EmailFactsForAgents`, no quoted text), plus the email's metadata. `valid` false:
    the grounding check failed and the agent got none of them."""

    email_id: uuid.UUID
    received_at: dt.datetime
    from_email: str | None
    valid: bool
    type: str | None
    invoice_refs: list[str]
    amounts: list[str]
    claim_type: str | None
    quantity: int | None
    asks_for: str | None
    promised_pay_date: dt.date | None
    language: str | None
    attachments: dict[str, int]  # images / pdf_documents / other: counts, never names


class ApprovalOut(BaseModel):
    user_id: uuid.UUID
    user_name: str | None = None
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


class EditIssueOut(BaseModel):
    code: str  # e.g. repeated_text, amount_not_in_facts, forbidden_legal
    detail: str  # what was found (the editor's own words, plain text)
    text: str  # what it means, in plain words


class MessageOut(BaseModel):
    id: uuid.UUID
    dispute_id: uuid.UUID | None  # a dispute's reply (3.7) ...
    collection_case_id: uuid.UUID | None = None  # ... or a collection reminder (4.1)
    required_role: str | None = None  # 4.1: "controller" for a final notice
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
    created_at: dt.datetime | None = None
    # 3.9, for the person asking: names, and what my Approve click would meet (the API is
    # the guard: an editor can't approve their own edit; no outbound right -> 403).
    approved_by_name: str | None = None
    edited_by_name: str | None = None
    edited_by_me: bool = False
    approve_blocked_reason: str | None = None
    # Demo 4: what my Reject click would meet (an analyst on a final notice: 403).
    reject_blocked_reason: str | None = None
    # Demo 4 finding 4: an edited draft's text as drafted (the approver's diff) and what the
    # edit broke (the same code checks as a draft; approving waits until it's empty).
    original_subject: str | None = None
    original_body: str | None = None
    edit_issues: list[EditIssueOut] = Field(default_factory=list)


class DisputeDetail(DisputeOut):
    decided_action: str | None
    decided_amount: str | None
    delivered_on: dt.date | None = None
    invoice_open_amount: str | None = None  # today's, for the Modify form's hint
    source_email_id: uuid.UUID | None = None
    facts: DisputeFactsOut | None = None
    may_decide: bool = False  # my role has the approve permission at all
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


async def _names(session: AsyncSession, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = [i for i in ids if i is not None]
    if not wanted:
        return {}
    rows = await session.execute(select(User.id, User.display_name).where(User.id.in_(wanted)))
    return {r.id: r.display_name for r in rows}


async def _message_blocked(
    session: AsyncSession, principal: Principal, m: OutboundMessage, issues: list[Issue]
) -> str | None:
    """What the outbound engine would refuse my Approve with (only a draft is decided)."""
    if m.status is not OutboundStatus.DRAFT:
        return None
    if m.edited_by == principal.user_id:
        what = "reply" if m.dispute_id is not None else "reminder"
        return f"You edited this {what}, so a different person must approve it."
    refusal = await _decide_refusal(session, principal, m, "approve")
    if refusal is not None:
        return refusal
    if issues:  # Demo 4 finding 4: `outbound.approve_message` refuses the same
        return f"The edited text fails the code checks: {issues_text(issues)}."
    return None


async def _decide_refusal(
    session: AsyncSession, principal: Principal, m: OutboundMessage, verb: str
) -> str | None:
    """The engine's refusals shared by Approve and Reject (`approvals._prepare`): a final
    notice needs a controller (4.1), and the role needs an outbound-message right."""
    refusal = role_refusal(principal.role, message_roles(m.required_role))
    if refusal is not None:
        return f"{refusal.title}. {refusal.detail}"
    if not has_permission(principal.role, Permission.APPROVE):
        return f"Your role ({principal.role.value}) can't {verb} replies."
    if await limit_for(session, principal.role, ActionType.OUTBOUND_MESSAGE) is None:
        return f"Your role ({principal.role.value}) has no right to {verb} outbound email here."
    return None


async def _message_reject_blocked(
    session: AsyncSession, principal: Principal, m: OutboundMessage
) -> str | None:
    """What the engine would refuse my Reject with (Demo 4 finding 3). No maker check: the
    editor may withdraw their own edit (`approvals.reject`)."""
    if m.status is not OutboundStatus.DRAFT:
        return None
    return await _decide_refusal(session, principal, m, "reject")


async def _message_view(
    session: AsyncSession,
    principal: Principal,
    m: OutboundMessage,
    names: dict[uuid.UUID, str] | None = None,
) -> MessageOut:
    if names is None:
        names = await _names(session, {m.approved_by, m.edited_by})
    out = _message(m)
    out.approved_by_name = None if m.approved_by is None else names.get(m.approved_by)
    out.edited_by_name = None if m.edited_by is None else names.get(m.edited_by)
    out.edited_by_me = m.edited_by == principal.user_id
    issues = await edit_issues(session, m) if m.status is OutboundStatus.DRAFT else []
    out.edit_issues = [
        EditIssueOut(code=i.code, detail=i.detail, text=issues_text([i])) for i in issues
    ]
    out.approve_blocked_reason = await _message_blocked(session, principal, m, issues)
    out.reject_blocked_reason = await _message_reject_blocked(session, principal, m)
    return out


def _message(m: OutboundMessage) -> MessageOut:
    return MessageOut(
        id=m.id,
        dispute_id=m.dispute_id,
        collection_case_id=m.collection_case_id,
        required_role=m.required_role,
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
        created_at=m.created_at,
        original_subject=m.original_subject,
        original_body=m.original_body,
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
    evidence = sorted(evidence, key=lambda e: int(e.handle[1:]))  # E1, E2, ... E10
    cards = await clause_cards(session, evidence)
    cited = {str(c.get("evidence_id")) for c in (rec or {}).get("claims", [])}
    names = await _names(
        session,
        {a.user_id for a in approvals}
        | {m.approved_by for m in messages}
        | {m.edited_by for m in messages},
    )
    open_amount = (
        None
        if d.invoice_id is None
        else await session.scalar(select(Invoice.open_amount).where(Invoice.id == d.invoice_id))
    )
    return DisputeDetail(
        **_row(d, name, number),
        delivered_on=d.delivered_on,
        invoice_open_amount=_money(open_amount),
        source_email_id=d.source_email_id,
        facts=await _facts(session, d.source_email_id),
        may_decide=has_permission(principal.role, Permission.APPROVE),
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
            claims=[
                ClaimOut(
                    text=str(c.get("text", "")),
                    evidence_id=str(c.get("evidence_id", "")),
                    evidence_row_id=c.get("evidence_row_id"),
                )
                for c in rec.get("claims", [])
            ],
            stop_reason=rec.get("stop_reason", ""),
            validation_errors=rec.get("validation_errors", []),
            escalation_required=bool(rec.get("escalation_required")),
            needs_role=rec.get("needs_role"),
            above_every_limit=bool(rec.get("above_every_limit")),
            model=rec.get("model"),
            tool_calls=int(rec.get("tool_calls") or 0),
        ),
        evidence=[_evidence(e, cards.get(e.id), e.handle in cited) for e in evidence],
        approvals=[
            ApprovalOut(
                user_id=a.user_id,
                user_name=names.get(a.user_id),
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
        messages=[await _message_view(session, principal, m, names) for m in messages],
    )


def _evidence(e: DisputeEvidence, card: ClauseCard | None, cited: bool) -> EvidenceOut:
    return EvidenceOut(
        id=e.id,
        handle=e.handle,
        kind=e.kind.value,
        tool=e.tool,
        ref=e.ref,
        excerpt=e.excerpt,
        score=None if e.score is None else str(e.score),
        cited=cited,
        clause=None
        if card is None
        else ClauseCardOut(
            document_id=card.document_id,
            document_title=card.document_title,
            section_no=card.section_no,
            section_title=card.section_title,
            page_start=card.page_start,
            page_end=card.page_end,
            text=card.text,
        ),
        fields=structured_fields(e),
    )


async def _facts(session: AsyncSession, email_id: uuid.UUID | None) -> DisputeFactsOut | None:
    """The agent view of the source email's facts (the 3.3 rule: invalid facts → none of
    them), with the email's metadata. Never `body_text` or the facts' quoted text."""
    if email_id is None:
        return None
    email = (
        await session.execute(
            select(
                EmailMessage.received_at, EmailMessage.from_email, EmailMessage.attachments
            ).where(EmailMessage.id == email_id)
        )
    ).one_or_none()
    if email is None:
        return None
    row = (
        await session.execute(
            select(ExtractedEmailFacts.facts, ExtractedEmailFacts.is_valid).where(
                ExtractedEmailFacts.email_id == email_id
            )
        )
    ).one_or_none()
    view = None if row is None else agent_view(row.facts, row.is_valid)
    return DisputeFactsOut(
        email_id=email_id,
        received_at=email.received_at,
        from_email=email.from_email,
        valid=view is not None,
        type=None if view is None else view.type,
        invoice_refs=[] if view is None else list(view.invoice_refs),
        amounts=[] if view is None else [f"{a:.2f}" for a in view.amounts],
        claim_type=None if view is None else view.claim_type,
        quantity=None if view is None else view.quantity,
        asks_for=None if view is None else view.asks_for,
        promised_pay_date=None if view is None else view.promised_pay_date,
        language=None if view is None else view.language,
        attachments=attachment_counts(email.attachments or []),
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
    return await _message_view(session, principal, await _get_message(session, message_id))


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
    return await _message_view(session, principal, m)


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
