"""The tenant's own bank accounts, and the check that a statement is for one of them (2.4c).

    register_bank_account(s, tenant_id, "AE07 0330 0001 1012 3456 001", label="Main AED")
    is_registered(s, "AE070330000110123456001")   -> True / False   (inside the tenant fence)

Why (agreed with the user 21 Nov 2026): a file in the tenant's folder, or one a person uploads,
can be another company's statement (a bank routing error, the wrong file picked). Loading it
would put another company's money in this tenant's books: wrong cash figures, tasks for nothing,
a coincidental amount approved against an invoice, and that company's transactions on screen.
Accounting systems make the same check on import (Odoo refuses a statement whose account isn't
the journal's). It fails closed: a tenant with no registered account can't load any file.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.bankfiles.base import IBAN, BankFileError
from cashflow.db.models.cash import TenantBankAccount


class UnknownBankAccountError(BankFileError):
    """The statement is for an account this tenant hasn't registered. The message masks the
    IBAN (it is shown to the uploader and written to logs); `iban` keeps it for the task."""

    def __init__(self, iban: str) -> None:
        super().__init__(f"the statement is for account {mask(iban)}, not one of this tenant's")
        self.iban = iban


def normalise_iban(raw: str) -> str:
    """`"ae07 0330 0001 1012 3456 001"` → `"AE070330000110123456001"`; refuses anything else."""
    iban = "".join(raw.split()).upper()
    if not IBAN.fullmatch(iban):
        raise ValueError("not an IBAN")
    return iban


def mask(iban: str) -> str:
    """`AE070330000110123456001` → `AE07…6001`: enough to recognise, not enough to copy."""
    return f"{iban[:4]}…{iban[-4:]}"


async def register_bank_account(
    s: AsyncSession, tenant_id: uuid.UUID, iban: str, *, label: str | None = None
) -> None:
    """Add an account to the tenant's list; registering it again changes nothing."""
    await s.execute(
        insert(TenantBankAccount)
        .values(tenant_id=tenant_id, iban=normalise_iban(iban), label=label)
        .on_conflict_do_nothing(index_elements=["tenant_id", "iban"])
    )


async def is_registered(s: AsyncSession, iban: str) -> bool:
    """RLS scopes the lookup to the session's tenant: another tenant's accounts never count."""
    found = await s.execute(
        select(TenantBankAccount.id).where(TenantBankAccount.iban == iban).limit(1)
    )
    return found.first() is not None
