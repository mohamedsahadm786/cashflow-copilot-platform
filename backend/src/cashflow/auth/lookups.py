"""The two pre-tenant auth lookups (docs/BLUEPRINT.md section 4.3, migration 0003)."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import Role


@dataclass(frozen=True, slots=True)
class LocalUser:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    password_hash: str | None
    is_active: bool
    locked_at: dt.datetime | None


@dataclass(frozen=True, slots=True)
class RefreshTokenRef:
    token_id: uuid.UUID
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    family_id: uuid.UUID
    state: str  # active | used | revoked | expired


async def find_local_user(
    sessionmaker: async_sessionmaker[AsyncSession], tenant_slug: str, email: str
) -> LocalUser | None:
    async with sessionmaker() as session, session.begin():
        row = (
            await session.execute(
                text("SELECT * FROM auth_find_local_user(:slug, :email)"),
                {"slug": tenant_slug, "email": email},
            )
        ).one_or_none()
    if row is None:
        return None
    return LocalUser(
        user_id=row.user_id,
        tenant_id=row.tenant_id,
        role=Role(row.role),
        password_hash=row.password_hash,
        is_active=row.is_active,
        locked_at=row.locked_at,
    )


async def find_refresh_token(
    sessionmaker: async_sessionmaker[AsyncSession], token_hash: str
) -> RefreshTokenRef | None:
    async with sessionmaker() as session, session.begin():
        row = (
            await session.execute(
                text("SELECT * FROM auth_find_refresh_token(:h)"), {"h": token_hash}
            )
        ).one_or_none()
    if row is None:
        return None
    return RefreshTokenRef(
        token_id=row.token_id,
        user_id=row.user_id,
        tenant_id=row.tenant_id,
        family_id=row.family_id,
        state=row.state,
    )
