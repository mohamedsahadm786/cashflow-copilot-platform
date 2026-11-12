"""The one way application code opens a database transaction for a tenant.

    async with tenant_transaction(sessionmaker, tenant_id) as session:
        invoices = await session.execute(select(Invoice))   # only this tenant's rows

How it isolates tenants (docs/BLUEPRINT.md section 4.2):
- It starts a transaction and runs `set_config('app.tenant_id', <id>, true)`. The `true`
  means "local": the setting disappears when the transaction ends, so a pooled connection
  can never carry one request's tenant into the next request.
- Postgres row-level security then filters every query and checks every write against it.
  A forgotten `WHERE tenant_id = ...` can't leak data; the database adds it anyway.
- It fails closed. If code commits inside the block, the next statement runs in a new
  transaction where the setting is gone, so it sees **no** rows rather than all of them.

Where `tenant_id` comes from: the verified JWT (API), the workflow input (workers), the
event envelope (consumers). Never the URL, the request body or an LLM. The type is
`uuid.UUID` on purpose: a raw string from a request can't be passed by accident.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.observability import context as log_context

_SET_TENANT = text("SELECT set_config('app.tenant_id', :tenant_id, true)")


@asynccontextmanager
async def tenant_transaction(
    sessionmaker: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one tenant. Commits on success, rolls back on error."""
    if not isinstance(tenant_id, uuid.UUID):
        raise TypeError(f"tenant_id must be a uuid.UUID, not {type(tenant_id).__name__}")
    async with sessionmaker() as session, session.begin():
        await session.execute(_SET_TENANT, {"tenant_id": str(tenant_id)})
        with log_context.bound(tenant_id=str(tenant_id)):
            yield session
