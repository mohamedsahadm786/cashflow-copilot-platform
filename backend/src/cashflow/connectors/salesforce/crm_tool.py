"""Connect, sync and disconnect a tenant's Salesforce org: operator tools (phase 4.0).

    make crm-connect TENANT=rimalcrest DOMAIN=<my-domain>.my.salesforce.com
    make crm-connect TENANT=rimalcrest DOMAIN=fake://corpus      (dev only: the demo org)
    make crm-sync TENANT=rimalcrest
    make crm-disconnect TENANT=rimalcrest

**Connect** reads `SF_CLIENT_ID` / `SF_CLIENT_SECRET` from `.env` (the sync's External Client
App, client credentials flow, run as the read-only integration user: docs/runbooks/
salesforce.md), then **one test call** (a token and `SELECT COUNT() FROM Account WHERE
Cashflow_Customer_Code__c != null`: the credentials, the Run As user and its access to the
field all work) and the currency check (multi-currency org? the org's currency). Only then,
in one transaction: the connection (created, or updated on a reconnect of the same domain)
with the secret **envelope-encrypted** like the Odoo key, status `active`, and an audit row
`connection.connected` (no secret). Nothing is stored when the test call fails.

**Sync** runs one `run_crm_sync` and the hold rule now, in this process (no Temporal needed;
the schedules do the same every 15 minutes once `make schedules` has run).

**Disconnect**: every Salesforce connection of the tenant `disabled`, its sealed secret
deleted, every active sales hold released (`crm_disconnected`) with its task closed, audit
`connection.disconnected`. `make schedules` then removes the CRM schedules.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.config import AppEnv, Settings, load_settings
from cashflow.connectors.base import ConnectorError
from cashflow.connectors.salesforce.client import API_VERSION, SalesforceClient, clean_domain
from cashflow.connectors.salesforce.connector import SalesforceConnector
from cashflow.crm.holds import evaluate_sales_holds, release_all, uae_today
from cashflow.db.enums import ActorType, ConnectionKind, ConnectionStatus, SalesHoldRelease
from cashflow.db.models.integrations import Connection
from cashflow.security.envelope import Kms, context_for, kms_from_settings, seal
from cashflow.sync.connections import create_connection, open_crm_connector
from cashflow.sync.crm import run_crm_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

FAKE_URL = "fake://corpus"


class CrmToolError(Exception):
    """Nothing was changed. The message is for the operator: never a secret in it."""


async def _existing(s: AsyncSession, key: str, value: str) -> Connection | None:
    found: Connection | None = (
        await s.execute(
            select(Connection)
            .where(
                Connection.kind == ConnectionKind.SALESFORCE,
                Connection.config[key].astext == value,
            )
            .order_by(Connection.created_at)
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    return found


@dataclass(frozen=True, slots=True)
class _Checked:
    config: dict[str, object]
    secret: str | None
    key: str
    value: str
    detail: str


async def test_org(
    settings: Settings,
    domain: str,
    *,
    client_id: str,
    client_secret: str,
    declared_currency: str | None = None,
    connector: SalesforceConnector | None = None,
) -> str:
    """6.6c (Settings -> Connections -> Salesforce, "Test connection"): the same checks as
    `connect`, nothing stored. Returns what the test saw; CrmToolError says what failed."""
    checked = await _check(settings, domain, connector, declared_currency, client_id, client_secret)
    return checked.detail


async def connect(
    sm: async_sessionmaker[AsyncSession],
    kms: Kms,
    settings: Settings,
    tenant_id: uuid.UUID,
    domain: str,
    *,
    connector: SalesforceConnector | None = None,
    declared_currency: str | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, str]:
    """Test the org, then store the connection. `connector` lets the tests pass a fake org.
    Returns (connection id, what the test call saw).

    `declared_currency` (e.g. "AED", from `make crm-connect … CURRENCY=AED`): a single-currency
    org has no `DefaultCurrencyIsoCode` field to read (it exists only with multiple currencies,
    found on the real org in 4.0), so the admin states the org's currency (Setup → Company
    Information → Currency Locale). Used only when the org's own answer is missing; ignored for a
    multi-currency org (every deal carries its code); refused if the org says otherwise.

    6.6c (Settings -> Connections -> Salesforce): `client_id` / `client_secret` typed by the
    tenant admin (instead of the operator's SF_CLIENT_ID / _SECRET), `actor_id` = that admin
    (the audit row names them)."""
    checked = await _check(settings, domain, connector, declared_currency, client_id, client_secret)
    config, secret, key, value, detail = (
        checked.config,
        checked.secret,
        checked.key,
        checked.value,
        checked.detail,
    )
    async with tenant_transaction(sm, tenant_id) as s:
        existing = await _existing(s, key, value)
        if existing is None:
            connection = await create_connection(
                s,
                kms,
                tenant_id=tenant_id,
                kind=ConnectionKind.SALESFORCE,
                display_name=f"Salesforce {value}"[:100],
                config=dict(config),
                secret=secret,
            )
        else:
            connection = existing
            connection.config = dict(config)
            if secret is not None:
                sealed = seal(kms, secret, context_for(tenant_id, ConnectionKind.SALESFORCE.value))
                connection.secret_ciphertext = sealed.ciphertext
                connection.wrapped_data_key = sealed.wrapped_data_key
                connection.kms_key_id = sealed.kms_key_id
            connection.status = ConnectionStatus.ACTIVE
            connection.last_error = connection.last_error_at = None
            await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM if actor_id is None else ActorType.USER,
            actor_id=actor_id,
            action="connection.connected",
            subject_type="connection",
            subject_id=connection.id,
            details={
                "provider": "salesforce",
                key: value,
                "reconnected": existing is not None,
                "check": detail,
            },
        )
    return connection.id, detail


async def _check(
    settings: Settings,
    domain: str,
    connector: SalesforceConnector | None,
    declared_currency: str | None,
    client_id: str | None,
    client_secret: str | None,
) -> _Checked:
    declared = (declared_currency or "").strip().upper() or None
    if declared is not None and not (len(declared) == 3 and declared.isalpha()):
        raise CrmToolError(f"CURRENCY must be a 3-letter ISO code like AED, not {declared!r}")
    if domain.strip() == FAKE_URL:
        if settings.app_env is AppEnv.PROD:
            raise CrmToolError("the fake CRM is for dev and test only")
        config: dict[str, object] = {"url": FAKE_URL}
        secret, key, value, detail = None, "url", FAKE_URL, "the demo org (corpus, in memory)"
    else:
        try:
            host = clean_domain(domain)
        except ConnectorError as exc:
            raise CrmToolError(str(exc)) from None
        if client_id is not None or client_secret is not None:
            if not client_id or not client_secret:
                raise CrmToolError("give both the consumer key (client id) and its secret")
            app_id, secret = client_id.strip(), client_secret.strip()
        elif not settings.sf_client_id or settings.sf_client_secret is None:
            raise CrmToolError("SF_CLIENT_ID and SF_CLIENT_SECRET must be set in .env")
        else:
            app_id, secret = settings.sf_client_id, settings.sf_client_secret.get_secret_value()
        sf = connector or SalesforceConnector(SalesforceClient(host, app_id, secret))
        try:
            check = await sf.check()
            multi, currency = await sf.detect_currency()
        except ConnectorError as exc:
            raise CrmToolError(f"the test call failed: {exc}") from None
        finally:
            await sf.aclose()
        source = "org" if currency else None
        if not multi and declared is not None:
            if currency is not None and currency != declared:
                raise CrmToolError(
                    f"the org says its currency is {currency}, not {declared}: check Setup → "
                    "Company Information → Currency Locale"
                )
            if currency is None:
                currency, source = declared, "declared"
        config = {
            "domain": host,
            "client_id": app_id,
            "api_version": API_VERSION,
            "multi_currency": multi,
            "corporate_currency": currency,
            "currency_source": source,
        }
        key, value = "domain", host
        shown = f"{currency}, declared" if source == "declared" else (currency or "unknown")
        money = "multiple currencies" if multi else f"one currency ({shown})"
        if not multi and currency is None:
            money += (
                ": every deal becomes a 'check the deal currency' task; connect again with"
                " CURRENCY=<the org's Currency Locale code, e.g. AED>"
            )
        detail = f"{check.detail}; {money}"
    return _Checked(config, secret, key, value, detail)


async def sync_now(
    sm: async_sessionmaker[AsyncSession], kms: Kms, settings: Settings, tenant_id: uuid.UUID
) -> list[str]:
    async with tenant_transaction(sm, tenant_id) as s:
        ids = (
            (
                await s.execute(
                    select(Connection.id).where(
                        Connection.kind == ConnectionKind.SALESFORCE,
                        Connection.status != ConnectionStatus.DISABLED,
                    )
                )
            )
            .scalars()
            .all()
        )
    lines = []
    today = uae_today()
    for connection_id in ids:
        async with tenant_transaction(sm, tenant_id) as s:
            sf = await open_crm_connector(
                s, kms, connection_id, allow_fake=settings.app_env is not AppEnv.PROD, today=today
            )
        try:
            r = await run_crm_sync(sm, tenant_id, connection_id, sf)
            calls = sf.client.calls
        finally:
            await sf.aclose()
        lines.append(
            f"synced {connection_id}: accounts linked {r.accounts_linked}, unlinked (ignored) "
            f"{r.accounts_unlinked}, contacts {r.contacts_written}, opportunities "
            f"{r.opportunities_written} (skipped {r.opportunities_skipped}), API calls {calls}"
            + (" [stopped early: API budget]" if r.throttled else "")
        )
    if ids:
        h = await evaluate_sales_holds(sm, tenant_id, today=today)
        lines.append(
            f"sales holds (today {today}): opened {h.opened}, released {h.released}, "
            f"kept {h.kept}, currency tasks +{h.currency_tasks_opened}/-{h.currency_tasks_closed}"
        )
    return lines


async def disconnect(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
) -> int:
    async with tenant_transaction(sm, tenant_id) as s:
        rows = (
            (
                await s.execute(
                    update(Connection)
                    .where(
                        Connection.kind == ConnectionKind.SALESFORCE,
                        Connection.status != ConnectionStatus.DISABLED,
                    )
                    .values(
                        status=ConnectionStatus.DISABLED,
                        last_error=None,
                        last_error_at=None,
                        secret_ciphertext=None,
                        wrapped_data_key=None,
                        kms_key_id=None,
                    )
                    .returning(Connection.id)
                )
            )
            .scalars()
            .all()
        )
        released = await release_all(s, tenant_id, SalesHoldRelease.CRM_DISCONNECTED)
        for connection_id in rows:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM if actor_id is None else ActorType.USER,
                actor_id=actor_id,
                action="connection.disconnected",
                subject_type="connection",
                subject_id=connection_id,
                details={"provider": "salesforce", "holds_released": released},
            )
    return len(rows)


async def _main(args: argparse.Namespace) -> int:
    settings = load_settings()
    kms = kms_from_settings(settings)
    engine = create_async_engine(settings.database_url.get_secret_value())
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenants = {t.slug: t.tenant_id for t in await list_active_tenants(sm)}
        tenant_id = tenants.get(args.tenant.strip().lower())
        if tenant_id is None:
            print(f"no active tenant {args.tenant!r}")
            return 1
        if args.command == "connect":
            connection_id, detail = await connect(
                sm, kms, settings, tenant_id, args.domain, declared_currency=args.currency
            )
            print(f"connected {connection_id}: {detail}")
            print("next: make crm-sync TENANT=… (now), make schedules (every 15 minutes)")
        elif args.command == "sync":
            lines = await sync_now(sm, kms, settings, tenant_id)
            print("\n".join(lines) or "no Salesforce connection: nothing to sync (CRM off)")
        else:
            n = await disconnect(sm, tenant_id)
            print(f"disconnected {n} Salesforce connection(s); next: make schedules")
    except (CrmToolError, ConnectorError) as exc:
        print(f"not done: {exc}")
        return 1
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("connect", help="test the org, then store the connection")
    c.add_argument("--tenant", required=True)
    c.add_argument("--domain", required=True, help="<my-domain>.my.salesforce.com")
    c.add_argument(
        "--currency",
        default=None,
        help="the org's currency when it has only one (Setup → Company Information), e.g. AED",
    )
    for name in ("sync", "disconnect"):
        sub.add_parser(name).add_argument("--tenant", required=True)
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
