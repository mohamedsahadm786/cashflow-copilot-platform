"""The "needs a person" inbox and the original email (BLUEPRINT 11.2; phase 3.9).

GET /api/v1/inbox/emails?after=…&limit=…       every tenant role (READ_DATA); newest first
GET /api/v1/inbox/tasks?kind=…&after=…&limit=…  every tenant role; open tasks, newest first
GET /api/v1/emails/{id}/original                every tenant role; the email's own text,
                                                audited `email.original_viewed`

**The inbox** (`cashflow.inbox`): every email a person must look at (`needs_review` with its
reason, and `spam`) and every open `ar_tasks` row, each with one sentence of what to do.
Subjects and senders are shown as plain text (the screen labels them untrusted); bodies are
never in the list.

**The original email** is for people only: the agents never see it (ADR-008; they get the
checked facts). It returns the stored plain text (`body_text`, already text: the mail parser
never keeps HTML) and the attachments' metadata (names, types, sizes: the files were never
opened), never rendered or followed by the server; the screen shows it as plain text in a
labelled box with no links. Each view writes one `email.original_viewed` audit row (who,
which email, how many characters: never the text), in the request's transaction, so the
answer is never sent without its audit row. `Cache-Control: no-store`: the text is not left
in a shared cache.

All reads run in the caller's tenant transaction (RLS): another tenant's email or task is
404 / absent, never a 403 that would say it exists.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import and_, or_, select

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.audit import log as audit
from cashflow.auth.permissions import Permission
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    EmailClassification,
    EmailStatus,
)
from cashflow.db.models.customers import ArTask, Invoice
from cashflow.db.models.ledger import AuditLog
from cashflow.db.models.mail import EmailMessage
from cashflow.inbox import REVIEW_ACTIONS, email_reason, task_advice, task_detail, task_reason

router = APIRouter(prefix="/api/v1", tags=["inbox"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Limit = Annotated[int, Query(ge=1, le=200)]
# The detail keys of a task a person may follow (ids and codes only, never free text).
TASK_LINK_KEYS = (
    "email_id",
    "dispute_id",
    "dispute_ref",
    "message_id",
    "connection_id",
    "sales_hold_id",  # 4.0: the screen's Release button
    "customer_id",
    "case_id",  # 4.1: the collection case
)


class AttachmentMeta(BaseModel):
    filename: str
    content_type: str
    size: int


class InboxEmailOut(BaseModel):
    id: uuid.UUID
    received_at: dt.datetime
    from_email: str | None
    subject: str  # untrusted: plain text only
    status: EmailStatus
    classification: str | None
    language: str | None
    size_bytes: int
    attachment_count: int
    reason: str  # unverified_sender | classifier_refused | facts_rejected | too_large | spam
    reason_detail: str | None
    what_to_do: str
    task_id: uuid.UUID | None  # its open task, when the step opened one


class InboxEmailPage(BaseModel):
    items: list[InboxEmailOut]
    next_after: uuid.UUID | None


class InboxTaskOut(BaseModel):
    id: uuid.UUID
    kind: ArTaskKind
    title: str
    reason: str
    reason_detail: str | None  # a reason written as a sentence (the matcher's)
    what_to_do: str
    assignee_role: str | None
    invoice_number: str | None
    links: dict[str, str]  # email_id / dispute_id / … / sales_hold_id / customer_id
    created_at: dt.datetime


class InboxTaskPage(BaseModel):
    items: list[InboxTaskOut]
    next_after: uuid.UUID | None


class OriginalEmailOut(BaseModel):
    id: uuid.UUID
    untrusted: bool = True  # always: the screen must label it
    from_email: str | None
    subject: str
    received_at: dt.datetime
    classification: str | None
    status: EmailStatus
    size_bytes: int
    body_text: str | None  # None: too large to read (open it in the mailbox)
    attachments: list[AttachmentMeta]


def _attachments(raw: list[dict[str, Any]] | None) -> list[AttachmentMeta]:
    return [
        AttachmentMeta(
            filename=str(a.get("filename") or "(no name)")[:300],
            content_type=str(a.get("content_type") or "application/octet-stream")[:200],
            size=int(a.get("size") or 0),
        )
        for a in (raw or [])
    ]


# ------------------------------------------------------------------ emails
@router.get("/inbox/emails", response_model=InboxEmailPage)
async def inbox_emails(
    principal: Reader,
    session: TenantSession,
    after: uuid.UUID | None = None,
    limit: Limit = 50,
) -> InboxEmailPage:
    query = select(EmailMessage).where(
        or_(
            EmailMessage.status == EmailStatus.NEEDS_REVIEW,
            and_(
                EmailMessage.status == EmailStatus.CLASSIFIED,
                EmailMessage.classification == EmailClassification.SPAM,
            ),
        )
    )
    if after is not None:
        query = query.where(EmailMessage.id < after)  # uuidv7: newest first by id
    emails = (await session.scalars(query.order_by(EmailMessage.id.desc()).limit(limit))).all()
    ids = [e.id for e in emails]
    why: dict[uuid.UUID, tuple[str, dict[str, Any]]] = {}
    tasks: dict[str, uuid.UUID] = {}
    if ids:
        # The latest review audit row per email (the index of migration 0020).
        rows = await session.execute(
            select(AuditLog.subject_id, AuditLog.action, AuditLog.details)
            .where(AuditLog.subject_id.in_(ids), AuditLog.action.in_(list(REVIEW_ACTIONS)))
            .order_by(AuditLog.subject_id, AuditLog.seq.desc())
            .distinct(AuditLog.subject_id)
        )
        why = {r.subject_id: (r.action, r.details or {}) for r in rows}
        open_tasks = await session.execute(
            select(ArTask.id, ArTask.details["email_id"].astext.label("email_id")).where(
                ArTask.status == ArTaskStatus.OPEN,
                ArTask.details["email_id"].astext.in_([str(i) for i in ids]),
            )
        )
        tasks = {r.email_id: r.id for r in open_tasks}
    items = []
    for e in emails:
        action, details = why.get(e.id, (None, {}))
        cls = None if e.classification is None else e.classification.value
        reason = email_reason(action, details, cls)
        items.append(
            InboxEmailOut(
                id=e.id,
                received_at=e.received_at,
                from_email=e.from_email,
                subject=e.subject,
                status=e.status,
                classification=cls,
                language=None if e.language is None else e.language.value,
                size_bytes=e.size_bytes,
                attachment_count=len(e.attachments or []),
                reason=reason.code,
                reason_detail=reason.detail,
                what_to_do=reason.advice,
                task_id=tasks.get(str(e.id)),
            )
        )
    return InboxEmailPage(items=items, next_after=items[-1].id if len(items) == limit else None)


# ------------------------------------------------------------------ tasks
@router.get("/inbox/tasks", response_model=InboxTaskPage)
async def inbox_tasks(
    principal: Reader,
    session: TenantSession,
    kind: ArTaskKind | None = None,
    after: uuid.UUID | None = None,
    limit: Limit = 50,
) -> InboxTaskPage:
    query = (
        select(ArTask, Invoice.number)
        .outerjoin(Invoice, Invoice.id == ArTask.invoice_id)
        .where(ArTask.status == ArTaskStatus.OPEN)
    )
    if kind is not None:
        query = query.where(ArTask.kind == kind)
    if after is not None:
        query = query.where(ArTask.id < after)
    rows = (await session.execute(query.order_by(ArTask.id.desc()).limit(limit))).all()
    items = []
    for t, number in rows:
        details = t.details or {}
        items.append(
            InboxTaskOut(
                id=t.id,
                kind=t.kind,
                title=t.title,
                reason=task_reason(t.kind.value, details),
                reason_detail=task_detail(details),
                what_to_do=task_advice(t.kind.value, details, t.title),
                assignee_role=None if t.assignee_role is None else t.assignee_role.value,
                invoice_number=number,
                links={k: str(details[k])[:100] for k in TASK_LINK_KEYS if details.get(k)},
                created_at=t.created_at,
            )
        )
    return InboxTaskPage(items=items, next_after=items[-1].id if len(items) == limit else None)


# ------------------------------------------------------------------ the original email
@router.get("/emails/{email_id}/original", response_model=OriginalEmailOut)
async def original_email(
    email_id: uuid.UUID, principal: Reader, session: TenantSession, response: Response
) -> OriginalEmailOut:
    e = await session.get(EmailMessage, email_id)
    if e is None:
        raise ProblemError("not-found", "No such email", 404)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="email.original_viewed",
        subject_type="email",
        subject_id=e.id,
        details={
            "email_id": str(e.id),
            "chars": 0 if e.body_text is None else len(e.body_text),
            "attachments": len(e.attachments or []),
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return OriginalEmailOut(
        id=e.id,
        from_email=e.from_email,
        subject=e.subject,
        received_at=e.received_at,
        classification=None if e.classification is None else e.classification.value,
        status=e.status,
        size_bytes=e.size_bytes,
        body_text=e.body_text,
        attachments=_attachments(e.attachments),
    )
