"""The demo environment on EKS with REAL systems (6.6 amendment of ADR-042): one Job, in order.

    python -m cashflow.demo.cloud_seed      (the app chart's seed Job, seed.mode=real)

APP_ENV=prod refuses the fake ERP, the fake mailbox and the fake CRM, so the cloud demo is
wired to real ones, each step idempotent (the Job runs again after every sync of the app):

1. **Odoo's demo data**: the corpus customers, contacts, 100 invoices and payments into the
   in-cluster Odoo 19 (`cashflow.connectors.odoo.demo_seed`, the admin's seed key), checked
   total by total. A second run finds everything and adds nothing.
2. **The tenant** (`cashflow.demo.seed` with a `RealErp`): people, limits, bank accounts, the
   REAL Odoo connection (the integration user's key, sealed with the KMS key before it is
   stored), the first ERP sync from Odoo, documents, bank files, matching. Skipped when the
   tenant exists.
3. **Salesforce** (`crm_tool.connect`, as `make crm-connect ... CURRENCY=AED`): only when the
   Job's environment has SF_CLIENT_ID, SF_CLIENT_SECRET and SF_DOMAIN (the GitHub environment
   secrets, through Secrets Manager); then one CRM sync. A refused login is reported loudly
   and the rest goes on: the app works without a CRM (sales holds stay off).
4. **The schedules** (`ensure_schedules`): every tenant's bank poll, ERP sync, CRM sync,
   mailbox sync / watch renewal, collections scan, in Temporal.

Gmail is not here: Google's consent is a person's, in the browser (Settings → Mailbox in the
app, docs/runbooks/aws.md section 11). Secrets come from the environment and are never printed.
"""

from __future__ import annotations

import asyncio
import os
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.client import Client

from cashflow.config import load_settings
from cashflow.connectors.base import ConnectorError
from cashflow.connectors.odoo import demo_seed
from cashflow.connectors.salesforce import crm_tool
from cashflow.demo.seed import RealErp, seed
from cashflow.observability import tracing
from cashflow.security.envelope import kms_from_settings
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.schedules import ensure_schedules

REQUIRED = ("ODOO_URL", "ODOO_DB", "ODOO_API_KEY", "ODOO_ADMIN_API_KEY", "DEMO_PASSWORD")
SALESFORCE = ("SF_CLIENT_ID", "SF_CLIENT_SECRET", "SF_DOMAIN")


def salesforce_login() -> tuple[str, str] | None:
    """(domain, currency) when the Job has a complete Salesforce login, else None."""
    if not all(os.environ.get(k, "").strip() for k in SALESFORCE):
        return None
    return os.environ["SF_DOMAIN"].strip(), os.environ.get("CRM_CURRENCY", "").strip()


async def connect_crm(slug: str, domain: str, currency: str) -> str:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenants = {t.slug: t.tenant_id for t in await list_active_tenants(sm)}
        tenant_id = tenants[slug]
        kms = kms_from_settings(settings)
        connection_id, detail = await crm_tool.connect(
            sm, kms, settings, tenant_id, domain, declared_currency=currency or None
        )
        synced = await crm_tool.sync_now(sm, kms, settings, tenant_id)
        return f"connected {connection_id}: {detail}; " + "; ".join(synced)
    finally:
        await engine.dispose()


async def schedules() -> dict[str, str]:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        return await ensure_schedules(client, async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


def main() -> int:
    missing = [k for k in REQUIRED if not os.environ.get(k)]
    if missing:
        print(f"cloud seed: missing {', '.join(missing)} (the Job's Secrets)")
        return 2
    url, database = os.environ["ODOO_URL"], os.environ["ODOO_DB"]

    print("1/4 Odoo: the demo customers and invoices", flush=True)
    try:
        result = asyncio.run(demo_seed.run(url, database, os.environ["ODOO_ADMIN_API_KEY"]))
    except (ConnectorError, demo_seed.SeedCheckError) as exc:
        print(f"    Odoo seed failed: {exc}")
        return 1
    print("    " + demo_seed.describe(result), flush=True)

    print("2/4 the tenant, connected to the real Odoo", flush=True)
    erp = RealErp(url, database, os.environ["ODOO_API_KEY"])
    try:
        code = asyncio.run(seed(os.environ["DEMO_PASSWORD"], password_given=True, erp=erp))
    except ConnectorError as exc:
        print(f"    the tenant was not created: {exc}")
        return 1
    if code != 0:
        return code

    print("3/4 Salesforce", flush=True)
    login = salesforce_login()
    if login is None:
        print("    CRM off: no SF_CLIENT_ID / SF_CLIENT_SECRET / SF_DOMAIN in the Job's Secret")
    else:
        try:
            master, _ = demo_seed.corpus_inputs()
            slug = str(master["tenant"]["slug"])
            print("    " + asyncio.run(connect_crm(slug, *login)), flush=True)
        except (crm_tool.CrmToolError, ConnectorError) as exc:
            # Loud, not fatal: the app runs without a CRM; fix the login and sync the app again.
            print(f"    SALESFORCE NOT CONNECTED: {exc}")

    print("4/4 Temporal schedules", flush=True)
    for schedule_id, what in asyncio.run(schedules()).items():
        print(f"    {what:8} {schedule_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
