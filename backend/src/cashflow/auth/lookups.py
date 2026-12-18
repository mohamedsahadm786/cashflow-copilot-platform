"""The pre-tenant auth lookups (docs/BLUEPRINT.md section 4.3): password login and refresh
(migration 0003), SSO (migration 0010)."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.auth.sso import SsoConfig
from cashflow.db.enums import Role, SsoProvider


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


@dataclass(frozen=True, slots=True)
class ResetRef:
    reset_id: uuid.UUID
    tenant_id: uuid.UUID


async def find_password_reset(
    sessionmaker: async_sessionmaker[AsyncSession], token_hash: str
) -> ResetRef | None:
    """6.6d (migration 0031): a reset link's row id and tenant, for an active tenant."""
    async with sessionmaker() as session, session.begin():
        row = (
            await session.execute(
                text("SELECT reset_id, tenant_id FROM auth_find_password_reset(:h)"),
                {"h": token_hash},
            )
        ).one_or_none()
    return None if row is None else ResetRef(row.reset_id, row.tenant_id)


@dataclass(frozen=True, slots=True)
class SsoUser:
    identity_id: uuid.UUID
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    is_active: bool
    locked_at: dt.datetime | None


async def find_sso_config(
    sessionmaker: async_sessionmaker[AsyncSession], tenant_slug: str, provider: SsoProvider
) -> SsoConfig | None:
    """The tenant's directory for this provider (phase 2.7); None = no SSO for it."""
    async with sessionmaker() as session, session.begin():
        row = (
            await session.execute(
                text("SELECT * FROM auth_find_sso_config(:slug, :provider)"),
                {"slug": tenant_slug, "provider": provider.value},
            )
        ).one_or_none()
    if row is None:
        return None
    return SsoConfig(
        tenant_id=row.tenant_id,
        provider=provider,
        issuer=row.issuer,
        allowed_email_domains=tuple(d.lower() for d in row.allowed_email_domains),
    )


async def find_sso_identity(
    sessionmaker: async_sessionmaker[AsyncSession], issuer: str, subject: str
) -> SsoUser | None:
    async with sessionmaker() as session, session.begin():
        row = (
            await session.execute(
                text("SELECT * FROM auth_find_sso_identity(:issuer, :subject)"),
                {"issuer": issuer, "subject": subject},
            )
        ).one_or_none()
    if row is None:
        return None
    return SsoUser(
        identity_id=row.identity_id,
        user_id=row.user_id,
        tenant_id=row.tenant_id,
        role=Role(row.role),
        is_active=row.is_active,
        locked_at=row.locked_at,
    )
