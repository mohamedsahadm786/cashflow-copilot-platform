"""Drive the mock ASP for a demo (phase 4.3; `docs/demo/WALKTHROUGH_4.3.md`). **Dev only.**

    make einvoice-submit TENANT=rimalcrest INVOICE=INV-2026-0076 [OUTCOME=AP|RE] [REASON="…"]
    make einvoice-rotate TENANT=rimalcrest       # a new webhook secret; the old one still verifies

`submit`:
1. the tenant's ASP connection (`mock://asp`), created on first use with a fresh `whsec_`
   secret (sealed) and the seller's TRN and name from `corpus/master_data.json`;
2. our invoice → a PINT AE document, checked against our own data (`einvoice.service.prepare`:
   a wrong total or buyer TRN never leaves);
3. the mock ASP "receives" it (in process) and returns its document id → the submission row
   (+ audit + outbox `einvoice.submitted`);
4. the mock ASP calls **our real webhook** with the signed MLS messages (AB, then AP or RE):
   the API at `--api` (default `http://localhost:8000`, `make api` running), or the app in
   this process with `--in-process`.

Then `make collections-scan TENANT=… TODAY=…` shows the invoice's case paused (or resumed)
without Temporal; with the event bus and workers running, the relay wakes it by itself.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.config import REPO_ROOT, AppEnv, Settings, load_settings
from cashflow.db.enums import ActorType, ConnectionKind, ConnectionStatus
from cashflow.db.models.einvoice import EInvoiceSubmission
from cashflow.db.models.integrations import Connection
from cashflow.einvoice import service, signing
from cashflow.einvoice.mock_asp import MockAsp, MockAspProvider, Outcome
from cashflow.einvoice.provider import (
    MOCK_URL,
    ProviderRefused,
    asp_config,
    new_secrets_blob,
    rotated,
    secrets_blob,
    webhook_secrets,
)
from cashflow.security.envelope import Kms, context_for, kms_from_settings, seal
from cashflow.sync.connections import create_connection
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

MASTER_DATA = REPO_ROOT / "corpus" / "master_data.json"
DISPLAY_NAME = "ASP (mock)"


def seller_from_corpus() -> tuple[str, str]:
    tenant = json.loads(MASTER_DATA.read_text(encoding="utf-8"))["tenant"]
    return str(tenant["trn"]), str(tenant["name"])


async def ensure_connection(
    sessions: async_sessionmaker[AsyncSession],
    kms: Kms,
    tenant_id: uuid.UUID,
    *,
    seller_trn: str,
    seller_name: str,
) -> uuid.UUID:
    """The tenant's active mock ASP connection, created (with a fresh secret) if missing."""
    async with tenant_transaction(sessions, tenant_id) as s:
        found = await s.scalar(
            select(Connection.id).where(
                Connection.kind == ConnectionKind.ASP,
                Connection.status == ConnectionStatus.ACTIVE,
            )
        )
        if found is not None:
            return found
        connection = await create_connection(
            s,
            kms,
            tenant_id=tenant_id,
            kind=ConnectionKind.ASP,
            display_name=DISPLAY_NAME,
            config=asp_config(seller_trn, seller_name, MOCK_URL),
            secret=new_secrets_blob(),
        )
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="einvoice.connected",
            subject_type="connection",
            subject_id=connection.id,
            details={"url": MOCK_URL},
        )
        return connection.id


async def rotate_secret(
    sessions: async_sessionmaker[AsyncSession], kms: Kms, tenant_id: uuid.UUID
) -> int:
    """A new secret first; the previous newest kept (both verify). Returns how many."""
    async with tenant_transaction(sessions, tenant_id) as s:
        connection = await s.scalar(
            select(Connection).where(Connection.kind == ConnectionKind.ASP).with_for_update()
        )
        if connection is None:
            raise LookupError("no ASP connection")
        secrets = rotated(webhook_secrets(kms, connection), signing.new_secret())
        sealed = seal(kms, secrets_blob(secrets), context_for(tenant_id, ConnectionKind.ASP.value))
        connection.secret_ciphertext = sealed.ciphertext
        connection.wrapped_data_key = sealed.wrapped_data_key
        connection.kms_key_id = sealed.kms_key_id
        await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="einvoice.secret_rotated",
            subject_type="connection",
            subject_id=connection.id,
            details={"active_secrets": len(secrets)},
        )
        return len(secrets)


@dataclass(frozen=True, slots=True)
class SubmitResult:
    submission_id: uuid.UUID
    document_id: str
    webhook_codes: list[int]
    status: str


async def submit_with_mock(
    sessions: async_sessionmaker[AsyncSession],
    kms: Kms,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    invoice_number: str,
    *,
    outcome: Outcome,
    api: httpx2.AsyncClient,
) -> SubmitResult:
    """Prepare → submit to the mock → record → the mock calls our webhook (via `api`)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        connection = await s.get(Connection, connection_id)
        if connection is None or connection.config.get("url") != MOCK_URL:
            raise service.SubmitRefused("not a mock ASP connection")
        prepared = await service.prepare(s, invoice_number, connection)
        secrets = webhook_secrets(kms, connection)
    asp = MockAsp(
        webhook_url=f"{str(api.base_url).rstrip('/')}/webhooks/einvoice/{connection_id}",
        secrets=secrets,
        http=api,
        outcome=outcome,
    )
    provider = MockAspProvider(asp)
    try:
        document_id = await provider.submit(prepared.xml, document_number=prepared.number)
    finally:
        await provider.aclose()
    async with tenant_transaction(sessions, tenant_id) as s:
        submission_id = await service.record_submission(
            s,
            tenant_id,
            connection_id=connection_id,
            prepared=prepared,
            document_id=document_id,
        )
    codes = await asp.deliver()
    async with tenant_transaction(sessions, tenant_id) as s:
        row = await s.get(EInvoiceSubmission, submission_id)
        status = row.status.value if row else "unknown"
    return SubmitResult(submission_id, document_id, codes, status)


@asynccontextmanager
async def api_client(settings: Settings, url: str | None) -> AsyncIterator[httpx2.AsyncClient]:
    """Our API: over HTTP at `url`, or the app in this process (no `make api` needed)."""
    if url:
        async with httpx2.AsyncClient(base_url=url, timeout=15) as client:
            yield client
        return
    from cashflow.main import create_app  # only the in-process mode needs the app

    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://api") as client,
    ):
        yield client


async def main_async(args: argparse.Namespace) -> int:
    settings = load_settings()
    if settings.app_env is AppEnv.PROD:
        print("the mock ASP is for dev and test only")
        return 2
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    kms = kms_from_settings(settings)
    try:
        tenant = next(
            (t for t in await list_active_tenants(sessions) if t.slug == args.tenant), None
        )
        if tenant is None:
            print(f"no active tenant {args.tenant!r}")
            return 1
        tid = tenant.tenant_id
        trn, name = seller_from_corpus()
        if args.step == "rotate":
            n = await rotate_secret(sessions, kms, tid)
            print(f"{args.tenant}: new webhook secret; {n} active (the old one still verifies)")
            return 0
        connection_id = await ensure_connection(
            sessions, kms, tid, seller_trn=trn, seller_name=name
        )
        outcome = (
            Outcome.reject(args.reason or "Buyer TRN does not match the FTA register", args.code)
            if args.outcome == "RE"
            else Outcome.accept()
        )
        async with api_client(settings, None if args.in_process else args.api) as api:
            try:
                done = await submit_with_mock(
                    sessions, kms, tid, connection_id, args.invoice, outcome=outcome, api=api
                )
            except (service.SubmitRefused, ProviderRefused) as exc:
                print(f"refused: {exc}")
                return 1
            except httpx2.ConnectError:
                print(f"no API at {args.api}: run `make api`, or pass IN_PROCESS=1")
                return 1
        print(f"{args.invoice}: submitted as {done.document_id}")
        print(f"  webhooks: {' '.join(str(c) for c in done.webhook_codes)} (one per MLS)")
        print(f"  e-invoice status: {done.status}")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("submit", "rotate"))
    parser.add_argument("--tenant", default="rimalcrest")
    parser.add_argument("--invoice", help="our invoice number, e.g. INV-2026-0076 (submit)")
    parser.add_argument("--outcome", choices=("AP", "RE"), default="AP")
    parser.add_argument("--reason", help="the ASP's words for an RE")
    parser.add_argument("--code", choices=("BV", "SV", "FD"), default="BV")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--in-process", action="store_true", help="run the API in this process")
    args = parser.parse_args()
    if args.step == "submit" and not args.invoice:
        parser.error("submit needs --invoice")
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
