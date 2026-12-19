"""Settings -> Connections (6.6c, ADR-043): a tenant admin connects the company's systems.

    GET    /api/v1/connections                     every connection, secrets never included
    POST   /api/v1/connections/odoo/test           {url, database, api_key}: nothing stored
    PUT    /api/v1/connections/odoo                the same, tested again, then saved sealed
    DELETE /api/v1/connections/odoo                disable, delete the sealed key
    POST   /api/v1/connections/salesforce/test     {domain, client_id, client_secret, currency?}
    PUT    /api/v1/connections/salesforce          tested again, then saved sealed (crm-connect)
    DELETE /api/v1/connections/salesforce          disable, release sales holds (crm-disconnect)
    POST   /api/v1/connections/{id}/sync           start the ERP / CRM sync now
    GET    /api/v1/connections/sso                 the SSO directories + our redirect URI
    PUT    /api/v1/connections/sso                 {provider, directory?, domains} (sso-config)
    DELETE /api/v1/connections/sso/{provider}

All `manage_tenant`. The same code paths as the operator tools (`make crm-connect`,
`make sso-config`), now with the admin as the audited actor. A secret goes in once and never
comes out: the list shows "connected as <login>", the status, the last sync and the last error.
An ERP URL passes the SSRF guard (`security/egress.py`: https, public addresses only; http and
private hosts only in dev / for CONNECTOR_PRIVATE_HOSTS). After a save or a disconnect the
tenant's Temporal schedules are brought up to date (the 15-minute ERP / CRM syncs).
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.fields import TrimmedSecret, TrimmedStr
from cashflow.api.mailbox import update_schedules
from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission
from cashflow.auth.sso_admin import configure_sso, remove_sso
from cashflow.config import AppEnv, Settings, WorkflowsBackend
from cashflow.connectors.base import ConnectorError
from cashflow.connectors.salesforce import crm_tool
from cashflow.connectors.salesforce.connector import SalesforceConnector
from cashflow.db.enums import ConnectionKind, ConnectionStatus, SsoProvider
from cashflow.db.models.access import Tenant, TenantSsoConfig
from cashflow.db.models.integrations import Connection
from cashflow.matching.service import rematch_unmatched
from cashflow.security.egress import EgressRefusedError, check_connector_url, system_resolver
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import open_erp_connector
from cashflow.sync.erp import run_erp_sync
from cashflow.sync.erp_connect import OdooCheck, disconnect_odoo, save_odoo, test_odoo
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/connections", tags=["connections"])
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]
SSO_CALLBACK = "/api/v1/auth/sso/callback"


# ------------------------------------------------------------------ the list
class ConnectionRow(BaseModel):
    connection_id: str
    kind: str
    display_name: str
    status: str
    connected_as: str | None  # Odoo login, Salesforce My Domain, the mailbox address
    detail: str | None  # Odoo URL + database; Salesforce currency
    demo: bool  # the corpus' fake system (dev only)
    last_synced_at: dt.datetime | None
    last_error: str | None
    last_error_at: dt.datetime | None


class ConnectionsOut(BaseModel):
    connections: list[ConnectionRow]
    odoo_http_allowed: bool  # dev/test: plain http accepted


def _row(c: Connection) -> ConnectionRow:
    cfg = c.config or {}
    demo = str(cfg.get("url", "")).startswith("fake://")
    connected_as: str | None
    detail: str | None = None
    if c.kind is ConnectionKind.ODOO:
        connected_as = str(cfg["login"]) if cfg.get("login") else None
        detail = f"{cfg.get('url', '')} / {cfg.get('database', '')}"
    elif c.kind is ConnectionKind.SALESFORCE:
        connected_as = str(cfg.get("domain") or cfg.get("url") or "") or None
        currency = cfg.get("corporate_currency")
        detail = (
            "multiple currencies"
            if cfg.get("multi_currency")
            else (f"one currency ({currency})" if currency else None)
        )
    else:
        connected_as = str(cfg.get("mailbox") or "") or None
    return ConnectionRow(
        connection_id=str(c.id),
        kind=c.kind.value,
        display_name=c.display_name,
        status=c.status.value,
        connected_as=connected_as,
        detail=detail,
        demo=demo,
        last_synced_at=c.last_synced_at,
        last_error=c.last_error,
        last_error_at=c.last_error_at,
    )


def _http_ok(settings: Settings) -> bool:
    return settings.app_env is not AppEnv.PROD


@router.get("")
async def list_connections(_: Admin, session: TenantSession, request: Request) -> ConnectionsOut:
    rows = (
        await session.scalars(select(Connection).order_by(Connection.kind, Connection.created_at))
    ).all()
    return ConnectionsOut(
        connections=[_row(c) for c in rows],
        odoo_http_allowed=_http_ok(request.app.state.settings),
    )


async def _schedules(request: Request) -> str:
    settings: Settings = request.app.state.settings
    if settings.workflows_backend is not WorkflowsBackend.TEMPORAL:
        return "pending"
    return "ok" if await update_schedules(settings, request.app.state.sessionmaker) else "pending"


# ------------------------------------------------------------------ Odoo
class OdooBody(BaseModel):
    url: TrimmedStr = Field(min_length=8, max_length=300)
    database: TrimmedStr = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    api_key: TrimmedSecret = Field(min_length=8, max_length=200)


class TestResult(BaseModel):
    ok: bool
    code: str | None  # unreachable, bad_key, wrong_database, missing_rights, blocked_address, ...
    message: str
    connected_as: str | None = None


class Saved(BaseModel):
    connection_id: str
    reconnected: bool
    connected_as: str | None
    schedules: str  # ok | pending


async def _odoo_check(request: Request, body: OdooBody) -> tuple[str, OdooCheck]:
    settings: Settings = request.app.state.settings
    try:
        url = await check_connector_url(
            body.url,
            allow_http=_http_ok(settings),
            private_hosts=settings.connector_private_hosts,
            # Tests put a fake DNS here; otherwise the system's resolver.
            resolver=getattr(request.app.state, "egress_resolver", None) or system_resolver,
        )
    except EgressRefusedError as exc:
        return body.url, OdooCheck(False, exc.code, str(exc))
    transport = getattr(request.app.state, "odoo_transport", None)  # tests: a stub Odoo
    check = await test_odoo(
        url, body.database, body.api_key.get_secret_value(), transport=transport
    )
    return url, check


@router.post("/odoo/test")
async def odoo_test(body: OdooBody, _: Admin, request: Request) -> TestResult:
    _url, check = await _odoo_check(request, body)
    return TestResult(ok=check.ok, code=check.code, message=check.message, connected_as=check.login)


@router.put("/odoo")
async def odoo_save(body: OdooBody, principal: Admin, request: Request) -> Saved:
    url, check = await _odoo_check(request, body)
    if not check.ok or check.login is None:
        raise ProblemError(
            "connection-test-failed",
            "The connection test failed",
            422,
            detail=check.message,
            code=check.code,
        )
    settings: Settings = request.app.state.settings
    connection_id, reconnected = await save_odoo(
        request.app.state.sessionmaker,
        kms_from_settings(settings),
        principal.tenant_id,
        principal.user_id,
        url=url,
        database=body.database,
        api_key=body.api_key.get_secret_value(),
        login=check.login,
    )
    return Saved(
        connection_id=str(connection_id),
        reconnected=reconnected,
        connected_as=check.login,
        schedules=await _schedules(request),
    )


class Disconnected(BaseModel):
    disconnected: int
    schedules: str


@router.delete("/odoo")
async def odoo_disconnect(principal: Admin, request: Request) -> Disconnected:
    n = await disconnect_odoo(
        request.app.state.sessionmaker, principal.tenant_id, principal.user_id
    )
    return Disconnected(disconnected=n, schedules=await _schedules(request))


# ------------------------------------------------------------------ Salesforce
class SalesforceBody(BaseModel):
    domain: TrimmedStr = Field(min_length=10, max_length=200)
    client_id: TrimmedStr = Field(min_length=10, max_length=300)
    client_secret: TrimmedSecret = Field(min_length=10, max_length=300)
    currency: str | None = Field(default=None, max_length=3)


def _sf_connector(request: Request) -> SalesforceConnector | None:
    """Tests put a fake org's connector factory here."""
    factory = getattr(request.app.state, "salesforce_factory", None)
    return factory() if factory is not None else None


@router.post("/salesforce/test")
async def salesforce_test(body: SalesforceBody, _: Admin, request: Request) -> TestResult:
    try:
        detail = await crm_tool.test_org(
            request.app.state.settings,
            body.domain,
            client_id=body.client_id,
            client_secret=body.client_secret.get_secret_value(),
            declared_currency=body.currency,
            connector=_sf_connector(request),
        )
    except crm_tool.CrmToolError as exc:
        return TestResult(ok=False, code="refused", message=str(exc))
    return TestResult(ok=True, code=None, message=detail, connected_as=body.domain.strip().lower())


@router.put("/salesforce")
async def salesforce_save(body: SalesforceBody, principal: Admin, request: Request) -> Saved:
    settings: Settings = request.app.state.settings
    try:
        connection_id, detail = await crm_tool.connect(
            request.app.state.sessionmaker,
            kms_from_settings(settings),
            settings,
            principal.tenant_id,
            body.domain,
            connector=_sf_connector(request),
            declared_currency=body.currency,
            client_id=body.client_id,
            client_secret=body.client_secret.get_secret_value(),
            actor_id=principal.user_id,
        )
    except crm_tool.CrmToolError as exc:
        raise ProblemError(
            "connection-test-failed",
            "The connection test failed",
            422,
            detail=str(exc),
            code="refused",
        ) from None
    return Saved(
        connection_id=str(connection_id),
        reconnected=False,
        connected_as=detail,
        schedules=await _schedules(request),
    )


@router.delete("/salesforce")
async def salesforce_disconnect(principal: Admin, request: Request) -> Disconnected:
    n = await crm_tool.disconnect(
        request.app.state.sessionmaker, principal.tenant_id, principal.user_id
    )
    return Disconnected(disconnected=n, schedules=await _schedules(request))


# ------------------------------------------------------------------ sync now
class SyncStarted(BaseModel):
    kind: str
    state: Literal["done", "started"]
    summary: str


async def _sync_inline(
    sm: async_sessionmaker[AsyncSession],
    settings: Settings,
    tenant_id: uuid.UUID,
    connection: Connection,
) -> str:
    kms = kms_from_settings(settings)
    allow_fake = settings.app_env is not AppEnv.PROD
    if connection.kind is ConnectionKind.ODOO:
        async with tenant_transaction(sm, tenant_id) as s:
            erp = await open_erp_connector(s, kms, connection.id, allow_fake=allow_fake)
        try:
            report = await run_erp_sync(sm, tenant_id, connection.id, erp)
        finally:
            await erp.aclose()
        if report.invoices_created + report.invoices_updated:
            await rematch_unmatched(sm, tenant_id)  # what the ErpSync workflow does after it
        return (
            f"customers +{report.customers_created} / ~{report.customers_updated}, invoices "
            f"+{report.invoices_created} / ~{report.invoices_updated}"
        )
    lines = await crm_tool.sync_now(sm, kms, settings, tenant_id)
    return "; ".join(lines) or "nothing to sync"


async def _sync_temporal(settings: Settings, tenant_id: uuid.UUID, connection: Connection) -> str:
    from temporalio.client import Client
    from temporalio.common import WorkflowIDConflictPolicy

    from cashflow.observability import tracing
    from cashflow.workflows.crm import CrmSync
    from cashflow.workflows.intake import ErpSync
    from cashflow.workflows.policies import WF_QUEUE
    from cashflow.workflows.types import CrmSyncRef, ErpSyncRef

    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        interceptors=tracing.temporal_interceptors(),
    )
    t, c = str(tenant_id), str(connection.id)
    if connection.kind is ConnectionKind.ODOO:
        erp = await client.start_workflow(
            ErpSync.run,
            ErpSyncRef(t, c),
            id=f"{t}:erp-sync:{c}:now",
            task_queue=WF_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        started = erp.id
    else:
        crm = await client.start_workflow(
            CrmSync.run,
            CrmSyncRef(t, c),
            id=f"{t}:crm-sync:{c}:now",
            task_queue=WF_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        started = crm.id
    return f"running ({started}); the last sync time updates when it finishes"


@router.post("/{connection_id}/sync")
async def sync_now(connection_id: uuid.UUID, principal: Admin, request: Request) -> SyncStarted:
    settings: Settings = request.app.state.settings
    sm = request.app.state.sessionmaker
    async with tenant_transaction(sm, principal.tenant_id) as s:
        connection = (
            await s.execute(select(Connection).where(Connection.id == connection_id))
        ).scalar_one_or_none()
    if connection is None:
        raise ProblemError("not-found", "No such connection", 404)
    if connection.kind not in (ConnectionKind.ODOO, ConnectionKind.SALESFORCE):
        raise ProblemError("not-syncable", "Mailboxes sync on their own (push + 15 minutes)", 409)
    if connection.status is ConnectionStatus.DISABLED:
        raise ProblemError("disabled", "This connection is disconnected", 409)
    try:
        if settings.workflows_backend is WorkflowsBackend.TEMPORAL:
            summary = await _sync_temporal(settings, principal.tenant_id, connection)
            return SyncStarted(kind=connection.kind.value, state="started", summary=summary)
        summary = await _sync_inline(sm, settings, principal.tenant_id, connection)
    except ConnectorError as exc:
        raise ProblemError("sync-failed", "The sync failed", 502, detail=str(exc)) from None
    return SyncStarted(kind=connection.kind.value, state="done", summary=summary)


# ------------------------------------------------------------------ SSO
class SsoRow(BaseModel):
    provider: str
    directory_id: str | None  # Entra only
    domains: list[str]
    test_url: str  # our SSO start for this company (opens the provider's sign-in)


class SsoOut(BaseModel):
    redirect_uri: str  # what the customer's IdP app must list as its redirect URI
    available: dict[str, bool]  # our OIDC client for that provider is configured
    configs: list[SsoRow]


class SsoBody(BaseModel):
    provider: SsoProvider
    directory: str | None = Field(default=None, max_length=36)
    domains: list[str] = Field(min_length=1, max_length=10)


def _sso_out(settings: Settings, slug: str, rows: list[TenantSsoConfig]) -> SsoOut:
    base = settings.public_web_url.rstrip("/")
    return SsoOut(
        redirect_uri=base + SSO_CALLBACK,
        available={
            "entra": bool(settings.oidc_entra_client_id and settings.oidc_entra_client_secret),
            "google": bool(settings.oidc_google_client_id and settings.oidc_google_client_secret),
        },
        configs=[
            SsoRow(
                provider=c.provider.value,
                directory_id=(
                    c.issuer.removeprefix("https://login.microsoftonline.com/").split("/")[0]
                    if c.provider is SsoProvider.ENTRA
                    else None
                ),
                domains=list(c.allowed_email_domains),
                test_url=f"{base}/api/v1/auth/sso/{c.provider.value}/start?tenant={slug}",
            )
            for c in rows
        ],
    )


async def _sso_state(
    session: AsyncSession, tenant_id: uuid.UUID
) -> tuple[str, list[TenantSsoConfig]]:
    tenant = await session.get(Tenant, tenant_id)
    rows = (await session.scalars(select(TenantSsoConfig).order_by(TenantSsoConfig.provider))).all()
    return (tenant.slug if tenant else ""), list(rows)


@router.get("/sso")
async def sso_list(principal: Admin, session: TenantSession, request: Request) -> SsoOut:
    slug, rows = await _sso_state(session, principal.tenant_id)
    return _sso_out(request.app.state.settings, slug, rows)


@router.put("/sso")
async def sso_save(body: SsoBody, principal: Admin, request: Request) -> SsoOut:
    sm = request.app.state.sessionmaker
    try:
        await configure_sso(
            sm, principal.tenant_id, body.provider, body.directory, body.domains, principal.user_id
        )
    except ValueError as exc:
        raise ProblemError("invalid-sso", "Check the SSO settings", 422, detail=str(exc)) from None
    async with tenant_transaction(sm, principal.tenant_id) as s:
        slug, rows = await _sso_state(s, principal.tenant_id)
        return _sso_out(request.app.state.settings, slug, rows)


@router.delete("/sso/{provider}")
async def sso_remove(provider: SsoProvider, principal: Admin, request: Request) -> SsoOut:
    sm = request.app.state.sessionmaker
    if not await remove_sso(sm, principal.tenant_id, provider, principal.user_id):
        raise ProblemError("not-found", "This provider is not set up", 404)
    async with tenant_transaction(sm, principal.tenant_id) as s:
        slug, rows = await _sso_state(s, principal.tenant_id)
        return _sso_out(request.app.state.settings, slug, rows)
