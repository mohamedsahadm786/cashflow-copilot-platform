"""Approval endpoints and the approval-limits settings (docs/BLUEPRINT.md sections 7, 11).

POST /api/v1/proposals/{id}/approve   Idempotency-Key required; the section 7 algorithm;
                                      a final approval also applies the payment (1.9)
POST /api/v1/proposals/{id}/reject    Idempotency-Key required
GET  /api/v1/approval-limits          controller, tenant_admin
PUT  /api/v1/approval-limits          tenant_admin: replaces the tenant's whole table
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api import idempotency
from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.audit import log as audit
from cashflow.auth import approvals
from cashflow.auth.approvals import ApprovalError, Approver, Outcome, Result
from cashflow.auth.permissions import Permission
from cashflow.db.enums import ActionType, ActorType, ApprovalSubject, Role
from cashflow.db.models.access import ApprovalLimit
from cashflow.matching.service import ApplyError, apply_proposal

router = APIRouter(prefix="/api/v1")

Decide = Callable[
    [AsyncSession, Approver, ApprovalSubject, uuid.UUID, str | None], Awaitable[Result]
]


class DecisionBody(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class AppliedOut(BaseModel):
    total: str
    unapplied_left: str
    task_id: str | None


class DecisionOut(BaseModel):
    """The response shape (documented for the generated client; built by `Result.as_json`)."""

    outcome: str  # approved | awaiting_controller | rejected | needs_manual_action
    subject_type: str
    subject_id: str
    amount: str | None
    approval_id: str | None
    step: int | None
    is_final: bool
    needs_role: str | None
    task_id: str | None
    applied: AppliedOut | None = None  # set when a final approval moved the money


async def _decide(
    decide: Decide,
    request: Request,
    principal: Principal,
    session: AsyncSession,
    subject_id: uuid.UUID,
    body: DecisionBody,
    key: str | None,
) -> JSONResponse:
    key = idempotency.check_key(key)
    req_hash = idempotency.request_hash("POST", request.url.path, body.model_dump())
    stored = await idempotency.lookup(session, principal.user_id, key, req_hash)
    if stored is not None:
        return JSONResponse(
            stored.body, status_code=stored.status, headers={"Idempotent-Replayed": "true"}
        )
    who = Approver(user_id=principal.user_id, tenant_id=principal.tenant_id, role=principal.role)
    try:
        result = await decide(
            session, who, ApprovalSubject.PAYMENT_PROPOSAL, subject_id, body.comment
        )
    except ApprovalError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
    payload = result.as_json()
    if result.outcome is Outcome.APPROVED:
        # The final approval moves the money in the same transaction (option A, kept in 2.3:
        # the books are right the moment the person clicks). The CashApplication workflow
        # only hears about it afterwards (the outbox → signal relay, 2.3b). If the money
        # can't move (an invoice changed meanwhile), the approval is rolled back with it.
        try:
            applied = await apply_proposal(
                session,
                principal.tenant_id,
                subject_id,
                actor_type=ActorType.USER,
                actor_id=principal.user_id,
            )
        except ApplyError as exc:
            raise ProblemError(exc.slug, exc.title, exc.status, detail=exc.detail) from None
        payload["applied"] = {
            "total": f"{applied.total:.2f}",
            "unapplied_left": f"{applied.unapplied_left:.2f}",
            "task_id": None if applied.task_id is None else str(applied.task_id),
        }
    await idempotency.store(
        session, principal.tenant_id, principal.user_id, key, req_hash, 200, payload
    )
    return JSONResponse(payload)


Approve = Annotated[Principal, Depends(require(Permission.APPROVE))]
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key")]


@router.post("/proposals/{proposal_id}/approve", response_model=DecisionOut)
async def approve_proposal(
    proposal_id: uuid.UUID,
    request: Request,
    principal: Approve,
    session: TenantSession,
    key: IdemKey = None,
    body: DecisionBody | None = None,
) -> JSONResponse:
    return await _decide(
        approvals.approve, request, principal, session, proposal_id, body or DecisionBody(), key
    )


@router.post("/proposals/{proposal_id}/reject", response_model=DecisionOut)
async def reject_proposal(
    proposal_id: uuid.UUID,
    request: Request,
    principal: Approve,
    session: TenantSession,
    key: IdemKey = None,
    body: DecisionBody | None = None,
) -> JSONResponse:
    return await _decide(
        approvals.reject, request, principal, session, proposal_id, body or DecisionBody(), key
    )


# ------------------------------------------------------------------ approval limits
class LimitItem(BaseModel):
    role: Role
    action_type: ActionType
    max_amount: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=2)

    @model_validator(mode="after")
    def _amount_matches_action(self) -> LimitItem:
        if self.role is Role.VIEWER:
            raise ValueError("a viewer can't approve anything (BLUEPRINT 12.4)")
        if self.action_type is ActionType.OUTBOUND_MESSAGE and self.max_amount is not None:
            raise ValueError("outbound messages have no amount: leave max_amount empty")
        if self.action_type is not ActionType.OUTBOUND_MESSAGE and self.max_amount is None:
            raise ValueError(f"{self.action_type.value} needs a max_amount")
        return self


class LimitsBody(BaseModel):
    limits: list[LimitItem] = Field(max_length=50)

    @model_validator(mode="after")
    def _no_duplicates(self) -> LimitsBody:
        pairs = [(i.role, i.action_type) for i in self.limits]
        if len(pairs) != len(set(pairs)):
            raise ValueError("each (role, action_type) may appear only once")
        return self


def _limits_json(rows: list[ApprovalLimit]) -> dict[str, list[dict[str, str | None]]]:
    return {
        "limits": [
            {
                "role": r.role.value,
                "action_type": r.action_type.value,
                "max_amount": None if r.max_amount is None else f"{r.max_amount:.2f}",
            }
            for r in sorted(rows, key=lambda r: (r.role.value, r.action_type.value))
        ]
    }


async def _all_limits(session: AsyncSession) -> list[ApprovalLimit]:
    return list((await session.execute(select(ApprovalLimit))).scalars().all())


@router.get("/approval-limits")
async def get_limits(
    _: Annotated[Principal, Depends(require(Permission.READ_LIMITS))], session: TenantSession
) -> dict[str, list[dict[str, str | None]]]:
    return _limits_json(await _all_limits(session))


@router.put("/approval-limits")
async def put_limits(
    body: LimitsBody,
    principal: Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))],
    session: TenantSession,
) -> dict[str, list[dict[str, str | None]]]:
    """Replace the tenant's whole table in one transaction: no half-updated limits.
    The audit row keeps both the old and the new table."""
    before = _limits_json(await _all_limits(session))["limits"]
    await session.execute(delete(ApprovalLimit))  # RLS: only this tenant's rows
    session.add_all(
        ApprovalLimit(
            tenant_id=principal.tenant_id,
            role=i.role,
            action_type=i.action_type,
            max_amount=i.max_amount,
        )
        for i in body.limits
    )
    await session.flush()
    after = _limits_json(await _all_limits(session))
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="approval_limits.replaced",
        subject_type="approval_limits",
        details={"before": before, "after": after["limits"]},
    )
    return after
