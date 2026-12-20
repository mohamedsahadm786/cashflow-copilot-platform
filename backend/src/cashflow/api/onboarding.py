"""The getting-started checklist and the AI-app switch (6.6c, ADR-043).

    GET /api/v1/onboarding/checklist   tenant_admin: what a new company still has to do,
                                       computed from real state (no stored progress)
    GET /api/v1/settings/ai-apps       tenant_admin: which AI apps may connect (MCP)
    PUT /api/v1/settings/ai-apps       {allowed: [...]}: a switched-off app's live grants are
                                       revoked at once (`app_disabled`) and new consents refused

Checklist items, in order, each with the Settings tab that does it:
    erp          an Odoo connection that isn't disconnected            -> connections
    first_sync   that connection synced once, or the company has invoices -> connections
    bank_account a registered bank account (statements load only for one) -> bank
    mailbox      a mailbox connection that isn't disconnected          -> mailbox
    team         more than one person (someone invited)                -> users
    documents    a contract or policy the dispute agent can cite (P2-11) -> documents
    crm, sso     optional                                              -> connections
`show` is true while a required item is open; the dashboard shows the card only then.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.audit import log as audit
from cashflow.auth.permissions import Permission
from cashflow.db.enums import ActorType, AiApp, ConnectionKind, ConnectionStatus
from cashflow.db.models.access import Tenant, TenantSsoConfig, User
from cashflow.db.models.cash import TenantBankAccount
from cashflow.db.models.customers import Invoice
from cashflow.db.models.documents import Document
from cashflow.db.models.integrations import Connection
from cashflow.db.models.mcp import McpGrant
from cashflow.oauth.clients import APP_NAMES
from cashflow.oauth.service import revoke_app_grants

router = APIRouter(prefix="/api/v1", tags=["onboarding"])
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]


class ChecklistItem(BaseModel):
    key: str
    label: str
    done: bool
    optional: bool
    tab: str  # the Settings tab that does it


class Checklist(BaseModel):
    show: bool
    items: list[ChecklistItem]


async def _live(s: AsyncSession, *kinds: ConnectionKind) -> list[Connection]:
    rows = await s.scalars(
        select(Connection).where(
            Connection.kind.in_(kinds), Connection.status != ConnectionStatus.DISABLED
        )
    )
    return list(rows.all())


@router.get("/onboarding/checklist")
async def checklist(_: Admin, session: TenantSession) -> Checklist:
    erp = await _live(session, ConnectionKind.ODOO)
    has_invoices = await session.scalar(select(Invoice.id).limit(1)) is not None
    banks = await session.scalar(select(TenantBankAccount.id).limit(1)) is not None
    mail = await _live(session, ConnectionKind.GMAIL, ConnectionKind.M365)
    people = int(await session.scalar(select(func.count()).select_from(User)) or 0)
    crm = await _live(session, ConnectionKind.SALESFORCE)
    sso = await session.scalar(select(TenantSsoConfig.id).limit(1)) is not None
    documents = await session.scalar(select(Document.id).limit(1)) is not None
    items = [
        ChecklistItem(
            key="erp",
            label="Connect your ERP (Odoo)",
            done=bool(erp),
            optional=False,
            tab="connections",
        ),
        ChecklistItem(
            key="first_sync",
            label="Run the first sync (customers and invoices)",
            done=has_invoices or any(c.last_synced_at is not None for c in erp),
            optional=False,
            tab="connections",
        ),
        ChecklistItem(
            key="bank_account",
            label="Add your bank account",
            done=banks,
            optional=False,
            tab="bank",
        ),
        ChecklistItem(
            key="mailbox",
            label="Connect the AR mailbox",
            done=bool(mail),
            optional=False,
            tab="mailbox",
        ),
        ChecklistItem(
            key="team", label="Invite your team", done=people > 1, optional=False, tab="users"
        ),
        # P2-11: without them the dispute agent finds no clause (Desert Falcon, 19 Dec).
        ChecklistItem(
            key="documents",
            label="Upload contracts and policies",
            done=documents,
            optional=False,
            tab="documents",
        ),
        ChecklistItem(
            key="crm",
            label="Connect Salesforce (optional)",
            done=bool(crm),
            optional=True,
            tab="connections",
        ),
        ChecklistItem(
            key="sso",
            label="Set up single sign-on (optional)",
            done=sso,
            optional=True,
            tab="connections",
        ),
    ]
    return Checklist(show=any(not i.done and not i.optional for i in items), items=items)


# ------------------------------------------------------------------ AI apps
class AiAppRow(BaseModel):
    app: str
    name: str
    allowed: bool
    live_grants: int  # people connected through it now


class AiApps(BaseModel):
    apps: list[AiAppRow]


class AiAppsBody(BaseModel):
    allowed: list[AiApp]


async def _apps(s: AsyncSession, tenant_id: object) -> AiApps:
    allowed = set(
        await s.scalar(select(Tenant.mcp_allowed_apps).where(Tenant.id == tenant_id)) or []
    )
    counts = dict(
        (
            await s.execute(
                select(McpGrant.app, func.count())
                .where(McpGrant.revoked_at.is_(None))
                .group_by(McpGrant.app)
            )
        ).all()
    )
    return AiApps(
        apps=[
            AiAppRow(
                app=a.value,
                name=APP_NAMES[a],
                allowed=a.value in allowed,
                live_grants=int(counts.get(a, 0)),
            )
            for a in AiApp
        ]
    )


@router.get("/settings/ai-apps")
async def ai_apps(principal: Admin, session: TenantSession) -> AiApps:
    return await _apps(session, principal.tenant_id)


@router.put("/settings/ai-apps")
async def ai_apps_save(
    body: AiAppsBody, principal: Admin, session: TenantSession, request: Request
) -> AiApps:
    before = set(
        await session.scalar(
            select(Tenant.mcp_allowed_apps)
            .where(Tenant.id == principal.tenant_id)
            .with_for_update()
        )
        or []
    )
    after = {a.value for a in body.allowed}
    await session.execute(
        update(Tenant)
        .where(Tenant.id == principal.tenant_id)
        .values(mcp_allowed_apps=sorted(after))
    )
    switched_off = {AiApp(a) for a in before - after}

    now = getattr(request.app.state, "now", None) or dt.datetime.now(dt.UTC)
    revoked = await revoke_app_grants(session, switched_off, now)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="mcp.apps_changed",
        subject_type="tenant",
        subject_id=principal.tenant_id,
        details={"before": sorted(before), "after": sorted(after), "grants_revoked": revoked},
    )
    return await _apps(session, principal.tenant_id)
