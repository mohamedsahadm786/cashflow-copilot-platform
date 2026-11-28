"""The rest of the tenant settings tab (phase 3.7b): dual approval and the email caps.

GET /api/v1/settings/dual-approval   controller, tenant_admin (like the limits: who decides
                                     needs to know when a second person is required)
PUT /api/v1/settings/dual-approval   tenant_admin: replaces the tenant's rules
GET /api/v1/settings/email-caps      tenant_admin
PUT /api/v1/settings/email-caps      tenant_admin

The approval limits are in `api/approvals.py` and the bank accounts in `api/bank_accounts.py`;
the screen puts the four side by side. Every write requires `manage_tenant` here, in the
API: the UI hiding the tab is only a convenience (BLUEPRINT 7 rule 4). Each change writes one
audit row with the values before and after, in the same transaction.

Ranges (approved by the user, 28 Nov 2026), also held by CHECK constraints (migration 0018):
- dual approval: per money action, an amount > 0 and at most AED 100,000,000, 2 decimals;
  no rule = off. A message has no amount, so it can't have one.
- `daily_contact_email_cap` 1-10 per address per day; `daily_email_cap` 1-5,000 per tenant
  per day. Not 0: a cap of 0 would block every email silently.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api.approvals import MAX_SETTING_AMOUNT
from cashflow.api.deps import Principal, TenantSession, require
from cashflow.audit import log as audit
from cashflow.auth.permissions import Permission
from cashflow.db.enums import ActionType, ActorType
from cashflow.db.models.access import DualApprovalRule, Tenant

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]
LimitReader = Annotated[Principal, Depends(require(Permission.READ_LIMITS))]


# ------------------------------------------------------------------ dual approval
class DualApprovalItem(BaseModel):
    action_type: ActionType
    above_amount: Decimal = Field(gt=0, le=MAX_SETTING_AMOUNT, max_digits=18, decimal_places=2)

    @model_validator(mode="after")
    def _money_action(self) -> DualApprovalItem:
        if self.action_type is ActionType.OUTBOUND_MESSAGE:
            raise ValueError("outbound messages have no amount: dual approval needs one")
        return self


class DualApprovalBody(BaseModel):
    rules: list[DualApprovalItem] = Field(max_length=2)

    @model_validator(mode="after")
    def _one_per_action(self) -> DualApprovalBody:
        actions = [r.action_type for r in self.rules]
        if len(actions) != len(set(actions)):
            raise ValueError("each action_type may appear only once")
        return self


class DualApprovalRow(BaseModel):
    action_type: str
    above_amount: str  # "20000.00"


class DualApprovalOut(BaseModel):
    rules: list[DualApprovalRow]  # an action not listed: one approval within a limit is enough


async def _dual_rules(session: AsyncSession) -> DualApprovalOut:
    rows = (
        (await session.execute(select(DualApprovalRule).order_by(DualApprovalRule.action_type)))
        .scalars()
        .all()
    )
    return DualApprovalOut(
        rules=[
            DualApprovalRow(action_type=r.action_type.value, above_amount=f"{r.above_amount:.2f}")
            for r in rows
        ]
    )


@router.get("/dual-approval", response_model=DualApprovalOut)
async def get_dual_approval(_: LimitReader, session: TenantSession) -> DualApprovalOut:
    return await _dual_rules(session)


@router.put("/dual-approval", response_model=DualApprovalOut)
async def put_dual_approval(
    body: DualApprovalBody, principal: Admin, session: TenantSession
) -> DualApprovalOut:
    """Replace the tenant's rules in one transaction (an empty list turns the rule off).
    Applies to the next decision, also on items already waiting (decision time)."""
    before = await _dual_rules(session)
    await session.execute(delete(DualApprovalRule))  # RLS: only this tenant's rows
    session.add_all(
        DualApprovalRule(
            tenant_id=principal.tenant_id, action_type=r.action_type, above_amount=r.above_amount
        )
        for r in body.rules
    )
    await session.flush()
    after = await _dual_rules(session)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="dual_approval.replaced",
        subject_type="dual_approval_rules",
        details={
            "before": [r.model_dump() for r in before.rules],
            "after": [r.model_dump() for r in after.rules],
        },
    )
    return after


# ------------------------------------------------------------------ email caps
class EmailCaps(BaseModel):
    """Outbound email caps per day, in the tenant's time zone (defence layer 6, 3.7)."""

    daily_contact_email_cap: int = Field(ge=1, le=10)  # to one address
    daily_email_cap: int = Field(ge=1, le=5000)  # the whole tenant


async def _tenant(session: AsyncSession) -> Tenant:
    # RLS on `tenants`: the only row visible is the caller's own tenant.
    return (await session.execute(select(Tenant).with_for_update())).scalar_one()


def _caps(t: Tenant) -> EmailCaps:
    return EmailCaps(
        daily_contact_email_cap=t.daily_contact_email_cap, daily_email_cap=t.daily_email_cap
    )


@router.get("/email-caps", response_model=EmailCaps)
async def get_email_caps(_: Admin, session: TenantSession) -> EmailCaps:
    return _caps(await _tenant(session))


@router.put("/email-caps", response_model=EmailCaps)
async def put_email_caps(body: EmailCaps, principal: Admin, session: TenantSession) -> EmailCaps:
    """The next send is counted against the new caps (they are read in the sending
    transaction, `cashflow.mail.outbound`)."""
    t = await _tenant(session)
    before = _caps(t)
    t.daily_contact_email_cap = body.daily_contact_email_cap
    t.daily_email_cap = body.daily_email_cap
    await session.flush()
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="email_caps.changed",
        subject_type="tenant",
        subject_id=principal.tenant_id,
        details={"before": before.model_dump(), "after": body.model_dump()},
    )
    return body
