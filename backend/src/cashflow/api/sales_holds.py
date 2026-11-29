"""Sales holds over HTTP (phase 4.0, ADR-021; BLUEPRINT 11.2).

GET  /api/v1/sales-holds?status=active&customer_id=…   every tenant role (READ_DATA)
POST /api/v1/sales-holds/{id}/release                   controller, tenant_admin
                                                        (`release_sales_hold`); body {comment}

A hold pauses dunning for its customer while a large CRM deal is open (`cashflow.crm.holds`).
Releasing it is a person's decision, made after confirming with the account owner (the
screen shows "confirm with <owner>"): who, when and the comment are recorded, with the audit
row and the outbox event `sales_hold.released`, in the request's transaction. Analysts and
viewers get 403 (the permission is checked here, in the API). Not an amount-limit approval:
releasing a hold moves no money, it lets a reminder go out (which is approved on its own).
Another tenant's hold is a 404 (RLS), never a 403.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import Select, select

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission
from cashflow.crm.holds import COMMENT_MAX, HoldError, release_sales_hold
from cashflow.db.enums import SalesHoldStatus
from cashflow.db.models.access import User
from cashflow.db.models.crm import SalesHold
from cashflow.db.models.customers import Customer

router = APIRouter(prefix="/api/v1", tags=["sales-holds"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
Releaser = Annotated[Principal, Depends(require(Permission.RELEASE_SALES_HOLD))]


class SalesHoldOut(BaseModel):
    id: uuid.UUID
    customer_id: uuid.UUID
    customer_name: str
    status: SalesHoldStatus
    opportunity_name: str
    amount: str  # "245000.00"
    currency: str
    close_date: dt.date
    owner_name: str | None  # the account owner: "confirm with <owner>"
    opened_at: dt.datetime
    released_at: dt.datetime | None
    release_reason: str | None
    released_by_name: str | None
    comment: str | None


class SalesHoldList(BaseModel):
    items: list[SalesHoldOut]


class ReleaseHoldBody(BaseModel):
    comment: str = Field(min_length=1, max_length=COMMENT_MAX)


def _out(h: SalesHold, customer_name: str, released_by: str | None) -> SalesHoldOut:
    return SalesHoldOut(
        id=h.id,
        customer_id=h.customer_id,
        customer_name=customer_name,
        status=h.status,
        opportunity_name=h.opportunity_name,
        amount=f"{h.amount:.2f}",
        currency=h.currency,
        close_date=h.close_date,
        owner_name=h.owner_name,
        opened_at=h.opened_at,
        released_at=h.released_at,
        release_reason=None if h.release_reason is None else h.release_reason.value,
        released_by_name=released_by,
        comment=h.comment,
    )


def _query() -> Select[SalesHold, str, str]:
    return (
        select(SalesHold, Customer.name, User.display_name)
        .join(Customer, Customer.id == SalesHold.customer_id)
        .outerjoin(User, User.id == SalesHold.released_by)
    )


@router.get("/sales-holds", response_model=SalesHoldList)
async def list_sales_holds(
    _: Reader,
    session: TenantSession,
    status: SalesHoldStatus | None = SalesHoldStatus.ACTIVE,
    customer_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> SalesHoldList:
    query = _query()
    if status is not None:
        query = query.where(SalesHold.status == status)
    if customer_id is not None:
        query = query.where(SalesHold.customer_id == customer_id)
    rows = (await session.execute(query.order_by(SalesHold.opened_at.desc()).limit(limit))).all()
    return SalesHoldList(items=[_out(h, name, by) for h, name, by in rows])


@router.post("/sales-holds/{hold_id}/release", response_model=SalesHoldOut)
async def release_hold(
    hold_id: uuid.UUID, body: ReleaseHoldBody, principal: Releaser, session: TenantSession
) -> SalesHoldOut:
    try:
        hold = await release_sales_hold(
            session,
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            hold_id=hold_id,
            comment=body.comment,
        )
    except HoldError as exc:
        raise ProblemError(exc.slug, exc.title, exc.status, exc.detail) from None
    row = (await session.execute(_query().where(SalesHold.id == hold.id))).one()
    return _out(row[0], row[1], row[2])
