"""Reading the audit log (docs/BLUEPRINT.md section 11.2; controller and tenant_admin).

GET /api/v1/audit?limit=50&before_seq=…   newest first, cursor = the last seq you saw
GET /api/v1/audit/verify                  recompute the tenant's whole hash chain
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.audit.log import verify_chain
from cashflow.auth.permissions import Permission
from cashflow.db.models.ledger import AuditLog

router = APIRouter(prefix="/api/v1")
Auditor = Annotated[Principal, Depends(require(Permission.READ_AUDIT))]


@router.get("/audit")
async def list_audit(
    principal: Auditor,
    session: TenantSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before_seq: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    query = select(AuditLog).where(AuditLog.tenant_id == principal.tenant_id)
    if before_seq is not None:
        query = query.where(AuditLog.seq < before_seq)
    rows = (await session.execute(query.order_by(AuditLog.seq.desc()).limit(limit))).scalars()
    entries = [
        {
            "seq": r.seq,
            "occurred_at": r.occurred_at.isoformat(),
            "actor_type": r.actor_type.value,
            "actor_id": None if r.actor_id is None else str(r.actor_id),
            "action": r.action,
            "subject_type": r.subject_type,
            "subject_id": None if r.subject_id is None else str(r.subject_id),
            "details": r.details,
            "hash": r.hash,
        }
        for r in rows
    ]
    next_cursor = entries[-1]["seq"] if len(entries) == limit else None
    return {"entries": entries, "next_before_seq": next_cursor}


@router.get("/audit/verify")
async def verify(principal: Auditor, session: TenantSession) -> dict[str, Any]:
    return (await verify_chain(session, principal.tenant_id)).as_json()
