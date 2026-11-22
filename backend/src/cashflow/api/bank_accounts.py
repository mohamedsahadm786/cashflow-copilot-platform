"""The tenant's registered bank accounts (phase 2.4d; the check itself is 2.4c).

GET    /api/v1/bank-accounts          the list
POST   /api/v1/bank-accounts          register one: {"iban": "...", "label": "..."}
DELETE /api/v1/bank-accounts/{id}     remove one

Tenant admins only (`manage_tenant`, like users and connections): this list decides whose
money a bank file may load. Registering is safe to repeat (the same IBAN twice → the existing
row, 200). Removing an account stops future files for it; statements already loaded stay.
Every change writes an audit row, with the IBAN masked (`AE07…6001`).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.audit import log as audit
from cashflow.auth.permissions import Permission
from cashflow.bankfiles.accounts import mask, normalise_iban
from cashflow.db.enums import ActorType
from cashflow.db.models.cash import TenantBankAccount

router = APIRouter(prefix="/api/v1", tags=["settings"])
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]


class BankAccountOut(BaseModel):
    id: uuid.UUID
    iban: str
    label: str | None
    created_at: dt.datetime


class BankAccountList(BaseModel):
    accounts: list[BankAccountOut]


class BankAccountIn(BaseModel):
    iban: str = Field(min_length=15, max_length=50)  # spaces allowed, as people type it
    label: str | None = Field(default=None, min_length=1, max_length=100)


def _out(row: TenantBankAccount) -> BankAccountOut:
    return BankAccountOut(id=row.id, iban=row.iban, label=row.label, created_at=row.created_at)


@router.get("/bank-accounts", response_model=BankAccountList)
async def list_bank_accounts(principal: Admin, session: TenantSession) -> BankAccountList:
    rows = (
        await session.execute(select(TenantBankAccount).order_by(TenantBankAccount.created_at))
    ).scalars()
    return BankAccountList(accounts=[_out(r) for r in rows])


@router.post(
    "/bank-accounts",
    response_model=BankAccountOut,
    status_code=201,
    responses={200: {"model": BankAccountOut, "description": "Already registered"}},
)
async def register_bank_account(
    body: BankAccountIn, principal: Admin, session: TenantSession
) -> BankAccountOut | JSONResponse:
    try:
        iban = normalise_iban(body.iban)
    except ValueError:
        raise ProblemError(
            "invalid-iban",
            "That is not an IBAN",
            422,
            detail="2 letters, 2 digits, then 11 to 30 letters or digits",
        ) from None
    existing = (
        await session.execute(select(TenantBankAccount).where(TenantBankAccount.iban == iban))
    ).scalar_one_or_none()
    if existing is not None:
        return JSONResponse(_out(existing).model_dump(mode="json"), status_code=200)
    row = TenantBankAccount(tenant_id=principal.tenant_id, iban=iban, label=body.label)
    session.add(row)
    await session.flush()
    await session.refresh(row)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="bank_account.registered",
        subject_type="bank_account",
        subject_id=row.id,
        details={"account": mask(iban), "label": body.label},
    )
    return _out(row)


@router.delete("/bank-accounts/{account_id}", status_code=204)
async def remove_bank_account(
    account_id: uuid.UUID, principal: Admin, session: TenantSession
) -> None:
    row = await session.get(TenantBankAccount, account_id)
    if row is None:  # RLS: another tenant's account looks exactly like a missing one
        raise ProblemError("not-found", "Bank account not found", 404)
    await session.delete(row)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="bank_account.removed",
        subject_type="bank_account",
        subject_id=account_id,
        details={"account": mask(row.iban), "label": row.label},
    )
