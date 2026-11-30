"""Cross-tenant lookups (docs/BLUEPRINT.md section 4.3).

These run **without** a tenant set. Each one calls a SECURITY DEFINER function that returns
only the columns it needs; the app role itself never bypasses row-level security.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@dataclass(frozen=True, slots=True)
class ActiveTenant:
    tenant_id: uuid.UUID
    slug: str


async def list_active_tenants(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> list[ActiveTenant]:
    """Every active tenant (id + slug only). Used to create per-tenant schedules."""
    async with sessionmaker() as session, session.begin():
        rows = await session.execute(
            text("SELECT tenant_id, slug FROM platform_list_active_tenants()")
        )
        return [ActiveTenant(tenant_id=r.tenant_id, slug=r.slug) for r in rows]


@dataclass(frozen=True, slots=True)
class MailConnectionRef:
    tenant_id: uuid.UUID
    connection_id: uuid.UUID


async def find_mail_connection(
    sessionmaker: async_sessionmaker[AsyncSession], provider: str, mailbox: str
) -> MailConnectionRef | None:
    """The tenant and connection a push for `mailbox` belongs to (3.1a, migration 0011).

    None when no active mailbox connection has that address, **or more than one does**
    (two tenants claiming one mailbox): a push is never routed by guessing."""
    async with sessionmaker() as session, session.begin():
        rows = (
            await session.execute(
                text("SELECT tenant_id, connection_id FROM mail_find_connection(:p, :m)"),
                {"p": provider, "m": mailbox},
            )
        ).all()
    if len(rows) != 1:
        return None
    return MailConnectionRef(tenant_id=rows[0].tenant_id, connection_id=rows[0].connection_id)


async def find_asp_connection(
    sessionmaker: async_sessionmaker[AsyncSession], connection_id: uuid.UUID
) -> MailConnectionRef | None:
    """The tenant of an e-invoice webhook (4.3, migration 0023): the URL names the ASP
    connection; only an active `asp` connection of an active tenant is found. The tenant is
    never taken from the request body."""
    async with sessionmaker() as session, session.begin():
        rows = (
            await session.execute(
                text("SELECT tenant_id, connection_id FROM einvoice_find_connection(:c)"),
                {"c": connection_id},
            )
        ).all()
    if len(rows) != 1:
        return None
    return MailConnectionRef(tenant_id=rows[0].tenant_id, connection_id=rows[0].connection_id)
