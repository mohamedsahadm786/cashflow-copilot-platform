"""Reading the audit log (docs/BLUEPRINT.md section 11.2; controller and tenant_admin).

GET /api/v1/audit?limit=50&before_seq=…   newest first, cursor = the last seq you saw
GET /api/v1/audit/verify                  recompute the tenant's whole hash chain
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.audit.log import verify_chain
from cashflow.auth.permissions import Permission
from cashflow.db.models.access import User
from cashflow.db.models.ledger import AuditLog

router = APIRouter(prefix="/api/v1")
Auditor = Annotated[Principal, Depends(require(Permission.READ_AUDIT))]


class AuditEntryOut(BaseModel):
    seq: int
    occurred_at: dt.datetime
    actor_type: str
    actor_id: uuid.UUID | None
    actor_name: str | None  # the user's display name (1.10); None for system/agent rows
    action: str
    subject_type: str
    subject_id: uuid.UUID | None
    details: dict[str, Any]
    hash: str


class AuditPage(BaseModel):
    entries: list[AuditEntryOut]
    next_before_seq: int | None


class ChainCheckOut(BaseModel):
    ok: bool
    rows_checked: int
    broken_at_seq: int | None
    reason: str | None
    head_hash: str | None


@router.get("/audit", response_model=AuditPage)
async def list_audit(
    principal: Auditor,
    session: TenantSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
) -> AuditPage:
    query = (
        select(AuditLog, User.display_name)
        .outerjoin(User, User.id == AuditLog.actor_id)
        .where(AuditLog.tenant_id == principal.tenant_id)
    )
    if before_seq is not None:
        query = query.where(AuditLog.seq < before_seq)
    rows = (await session.execute(query.order_by(AuditLog.seq.desc()).limit(limit))).all()
    entries = [
        AuditEntryOut(
            seq=r.seq,
            occurred_at=r.occurred_at,
            actor_type=r.actor_type.value,
            actor_id=r.actor_id,
            actor_name=name,
            action=r.action,
            subject_type=r.subject_type,
            subject_id=r.subject_id,
            details=r.details,
            hash=r.hash,
        )
        for r, name in rows
    ]
    next_cursor = entries[-1].seq if len(entries) == limit else None
    return AuditPage(entries=entries, next_before_seq=next_cursor)


@router.get("/audit/verify", response_model=ChainCheckOut)
async def verify(principal: Auditor, session: TenantSession) -> ChainCheckOut:
    return ChainCheckOut(**(await verify_chain(session, principal.tenant_id)).as_json())
