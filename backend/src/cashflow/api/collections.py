"""Collection cases (phase 4.1; BLUEPRINT 11.2).

GET  /api/v1/collections?status=…&limit=…   every tenant role; most urgent first
GET  /api/v1/collections/{id}               the case, its timeline (every audited step,
                                            draft, approval, pause, send), its drafts with
                                            their messages, its open tasks
POST /api/v1/collections/{id}/stop          analyst and up (APPROVE); a comment is required
POST /api/v1/collections/{id}/skip          analyst and up; skips the waiting draft's step

A reminder draft is decided through the outbound-message endpoints of 3.7
(`/api/v1/outbound-messages/{id}`, `/approve`, `/reject`): the same engine, the same
maker-checker on an edit, and **a final notice needs a controller** (403
`final-notice-needs-controller`, enforced by the approvals engine; each message's
`approve_blocked_reason` says so for the screen).

"Today" (days overdue, the step to skip) is the UAE date, from `app.state.today` when a test
sets one, else `uae_today()`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.disputes import MessageOut, _message_view, _names
from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission, has_permission
from cashflow.collections import case as cases
from cashflow.collections.cadence import STEP_NAMES, Step, days_overdue
from cashflow.crm.holds import uae_today
from cashflow.db.enums import ArTaskStatus, CollectionStatus
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.collections import CollectionCase, CollectionDraft
from cashflow.db.models.customers import ArTask, Customer, Invoice
from cashflow.db.models.ledger import AuditLog

router = APIRouter(prefix="/api/v1", tags=["collections"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Decider = Annotated[Principal, Depends(require(Permission.APPROVE))]
Limit = Annotated[int, Query(ge=1, le=500)]
COMMENT_MAX = 500


def api_today(request: Request) -> dt.date:
    clock = getattr(request.app.state, "today", None)
    return clock() if callable(clock) else uae_today()


Today = Annotated[dt.date, Depends(api_today)]


class CollectionCaseOut(BaseModel):
    id: uuid.UUID
    invoice_id: uuid.UUID
    invoice_number: str
    customer_id: uuid.UUID
    customer_name: str
    open_amount: str
    currency: str
    due_date: dt.date
    days_overdue: int  # to today (the production rule, unchanged)
    # Demo 4 finding 6: the case's own "as of": the UAE date it was last evaluated (the
    # scan's today, which a demo may set) and the days overdue on that date. Before the
    # first evaluation: today and `days_overdue`.
    as_of: dt.date
    days_overdue_as_of: int
    step: int | None
    step_name: str | None
    status: CollectionStatus
    paused_reason: str | None
    next_action_on: dt.date | None
    outcome: str | None
    promised_until: dt.date | None
    waiting_for_approval: bool


class CollectionPage(BaseModel):
    items: list[CollectionCaseOut]


class TimelineItemOut(BaseModel):
    at: dt.datetime
    action: str  # collection_case.paused, outbound_message.approved, ...
    actor_type: str
    actor_name: str | None
    details: dict[str, Any]


class CollectionDraftOut(BaseModel):
    id: uuid.UUID
    step: int
    step_name: str
    tone: str
    language: str
    source: str  # model | template
    prompt: str | None
    model: str | None
    fallback_reason: str | None
    failed_checks: list[dict[str, Any]]
    status: str
    created_at: dt.datetime
    message: MessageOut


class CollectionTaskOut(BaseModel):
    id: uuid.UUID
    title: str
    reason: str | None
    assignee_role: str | None
    created_at: dt.datetime


class CollectionCaseDetail(CollectionCaseOut):
    issue_date: dt.date
    invoice_total: str
    may_decide: bool
    drafts: list[CollectionDraftOut]
    timeline: list[TimelineItemOut]
    tasks: list[CollectionTaskOut]


class StopIn(BaseModel):
    comment: str = Field(min_length=1, max_length=COMMENT_MAX)


class SkipIn(BaseModel):
    comment: str | None = Field(default=None, max_length=COMMENT_MAX)


def _money(x: Decimal) -> str:
    return f"{x:.2f}"


def _row(c: CollectionCase, inv: Invoice, customer: str, today: dt.date) -> dict[str, Any]:
    return {
        "id": c.id,
        "invoice_id": c.invoice_id,
        "invoice_number": inv.number,
        "customer_id": c.customer_id,
        "customer_name": customer,
        "open_amount": _money(inv.open_amount),
        "currency": inv.currency,
        "due_date": inv.due_date,
        "days_overdue": days_overdue(inv.due_date, today),
        "as_of": c.evaluated_on or today,
        "days_overdue_as_of": days_overdue(inv.due_date, c.evaluated_on or today),
        "step": c.step,
        "step_name": None if c.step is None else STEP_NAMES[Step(c.step)],
        "status": c.status,
        "paused_reason": None if c.paused_reason is None else c.paused_reason.value,
        "next_action_on": c.next_action_on,
        "outcome": None if c.outcome is None else c.outcome.value,
        "promised_until": c.promised_until,
        "waiting_for_approval": c.status is CollectionStatus.WAITING_APPROVAL,
    }


# Most urgent first: waiting for a person, then paused, then the rest; oldest due date first.
_ORDER = {
    CollectionStatus.WAITING_APPROVAL: 0,
    CollectionStatus.PAUSED: 1,
    CollectionStatus.ACTIVE: 2,
    CollectionStatus.STOPPED: 3,
    CollectionStatus.CLOSED: 4,
}


@router.get("/collections", response_model=CollectionPage)
async def list_collections(
    _: Reader,
    session: TenantSession,
    today: Today,
    status: CollectionStatus | None = None,
    limit: Limit = 200,
) -> CollectionPage:
    query = (
        select(CollectionCase, Invoice, Customer.name)
        .join(Invoice, Invoice.id == CollectionCase.invoice_id)
        .join(Customer, Customer.id == CollectionCase.customer_id)
        .order_by(Invoice.due_date, CollectionCase.id)
        .limit(limit)
    )
    if status is not None:
        query = query.where(CollectionCase.status == status)
    rows = (await session.execute(query)).all()
    items = [CollectionCaseOut(**_row(c, inv, name, today)) for c, inv, name in rows]
    items.sort(key=lambda r: (_ORDER[r.status], r.due_date))
    return CollectionPage(items=items)


async def _get(session: TenantSession, case_id: uuid.UUID) -> tuple[CollectionCase, Invoice, str]:
    row = (
        await session.execute(
            select(CollectionCase, Invoice, Customer.name)
            .join(Invoice, Invoice.id == CollectionCase.invoice_id)
            .join(Customer, Customer.id == CollectionCase.customer_id)
            .where(CollectionCase.id == case_id)
        )
    ).one_or_none()
    if row is None:
        raise ProblemError("not-found", "No such collection case", 404)
    return row[0], row[1], row[2]


@router.get("/collections/{case_id}", response_model=CollectionCaseDetail)
async def get_collection(
    case_id: uuid.UUID, principal: Reader, session: TenantSession, today: Today
) -> CollectionCaseDetail:
    c, inv, customer = await _get(session, case_id)
    pairs = (
        await session.execute(
            select(CollectionDraft, OutboundMessage)
            .join(OutboundMessage, OutboundMessage.id == CollectionDraft.message_id)
            .where(CollectionDraft.case_id == c.id)
            .order_by(CollectionDraft.created_at.desc())
        )
    ).all()
    message_ids = [m.id for _, m in pairs]
    audit_rows = list(
        await session.scalars(
            select(AuditLog)
            .where(or_(AuditLog.subject_id == c.id, AuditLog.subject_id.in_(message_ids)))
            .order_by(AuditLog.seq)
        )
    )
    names = await _names(
        session,
        {a.actor_id for a in audit_rows}
        | {m.approved_by for _, m in pairs}
        | {m.edited_by for _, m in pairs},
    )
    drafts = [
        CollectionDraftOut(
            id=d.id,
            step=d.step,
            step_name=STEP_NAMES[Step(d.step)],
            tone=d.tone,
            language=d.language.value,
            source=d.source,
            prompt=d.prompt,
            model=d.model,
            fallback_reason=d.fallback_reason,
            failed_checks=d.checks,
            status=d.status.value,
            created_at=d.created_at,
            message=await _message_view(session, principal, m, names),
        )
        for d, m in pairs
    ]
    timeline = [
        TimelineItemOut(
            at=a.occurred_at,
            action=a.action,
            actor_type=a.actor_type.value,
            actor_name=None if a.actor_id is None else names.get(a.actor_id),
            # Ids, codes and dates; a person's comment is their own words (shown to people).
            details={k: v for k, v in (a.details or {}).items() if k not in ("to",)},
        )
        for a in audit_rows
    ]
    tasks = [
        CollectionTaskOut(
            id=t.id,
            title=t.title,
            reason=(t.details or {}).get("reason"),
            assignee_role=None if t.assignee_role is None else t.assignee_role.value,
            created_at=t.created_at,
        )
        for t in await session.scalars(
            select(ArTask)
            .where(
                ArTask.details["case_id"].astext == str(c.id),
                ArTask.status == ArTaskStatus.OPEN,
            )
            .order_by(ArTask.created_at)
        )
    ]
    return CollectionCaseDetail(
        **_row(c, inv, customer, today),
        issue_date=inv.issue_date,
        invoice_total=_money(inv.total_amount),
        may_decide=has_permission(principal.role, Permission.APPROVE),
        drafts=drafts,
        timeline=timeline,
        tasks=tasks,
    )


@router.post("/collections/{case_id}/stop", response_model=CollectionCaseOut)
async def stop_collection(
    case_id: uuid.UUID, body: StopIn, principal: Decider, session: TenantSession, today: Today
) -> CollectionCaseOut:
    try:
        await cases.stop_case(session, principal.user_id, case_id, body.comment)
    except cases.CaseError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
    c, inv, customer = await _get(session, case_id)
    return CollectionCaseOut(**_row(c, inv, customer, today))


@router.post("/collections/{case_id}/skip", response_model=CollectionCaseOut)
async def skip_collection_step(
    case_id: uuid.UUID,
    principal: Decider,
    session: TenantSession,
    today: Today,
    body: SkipIn | None = None,
) -> CollectionCaseOut:
    body = body or SkipIn()
    try:
        await cases.skip_step(session, principal.user_id, case_id, body.comment, today)
    except cases.CaseError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
    c, inv, customer = await _get(session, case_id)
    return CollectionCaseOut(**_row(c, inv, customer, today))
