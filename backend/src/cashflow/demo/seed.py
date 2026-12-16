"""Load the demo tenant: Rimalcrest, its people, the corpus ERP, the 13 bank files, matched.

    make seed-demo                       (Postgres + RustFS up; prints the demo password)
    uv run python -m cashflow.demo.seed --password '…'

What it does, in order (each step is the real code path, not a shortcut):
1. the tenant `rimalcrest` with the default approval limits (§5.1) and no dual-approval rule
   (off, 3.7b: the earlier demos keep one approval within a limit; the 3.7b walkthrough sets it);
2. five people, one password for all (given, or a random one printed once):
   priya (analyst), noura (analyst), omar (controller), sara (controller), admin (tenant_admin);
3. an Odoo connection (envelope-encrypted) and `run_erp_sync` against the corpus fake ERP:
   10 customers, 100 invoices; then the customers' aliases from `master_data.json` (the AR
   team keeps them, the ERP doesn't);
3b. (3.1a) the AR mailbox: a GMAIL connection to the corpus fake mailbox (110 emails).
   Nothing is fetched here: `make schedules` + `make worker` (or `make mail-sync
   TENANT=rimalcrest`) do that, through the real workflows;
3c. (3.4) the 25 past disputes (`corpus/disputes`), for search. They become searchable with
   `make embed-backfill TENANT=rimalcrest` (vectors through the gateway; replay by default);
3d. (3.5) the 10 MSAs and 3 policies (`corpus/msas`, `corpus/policies`): stored in RustFS,
   parsed into section trees, each section summarized through the gateway (`LLM_MODE`:
   replay by default, so the recorded summaries, $0), for `find_clause`;
4. `ingest_bank_file` for the 13 corpus files (originals into RustFS);
5. `match_new_lines`: 12 auto-applied, 17 for review, 10 tasks.

It never changes an existing tenant: if `rimalcrest` is there it says so and stops. To start
again: `make db-downgrade db-upgrade` (empties the dev database), then seed.

**Real systems (6.6 amendment, EKS):** `seed(..., erp=RealErp(url, database, key))` (called by
`cashflow.demo.cloud_seed`) makes step 3 a REAL Odoo: the key is tried first (nothing is
written if Odoo refuses it), the connection holds it sealed with the KMS key, and the sync
reads the customers and invoices from that Odoo (which `cashflow.connectors.odoo.demo_seed`
loaded from the same corpus). No fake mailbox (3b) either: the real Gmail mailbox is connected
by the tenant admin from the app (Settings → Mailbox), the only way prod accepts.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
import uuid
from dataclasses import dataclass, field

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.auth.approvals import seed_default_limits
from cashflow.auth.passwords import WeakPasswordError, hash_password
from cashflow.bankfiles.accounts import register_bank_account
from cashflow.bankfiles.ingest import ingest_bank_file
from cashflow.config import REPO_ROOT, load_settings
from cashflow.connectors.base import ErpConnector
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.odoo import OdooConnector
from cashflow.db.enums import ActorType, BankLineStatus, ConnectionKind, Role
from cashflow.disputes.history import corpus_past_disputes, load_past_disputes
from cashflow.documents.corpus import index_corpus_documents
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.matching.service import match_new_lines
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import object_store_from_settings
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

CORPUS = REPO_ROOT / "corpus"
PEOPLE = (
    ("priya", "Priya Nair", Role.ANALYST),
    ("noura", "Noura Al Mansoori", Role.ANALYST),
    ("omar", "Omar Haddad", Role.CONTROLLER),
    ("sara", "Sara Khan", Role.CONTROLLER),
    ("admin", "Rimalcrest Admin", Role.TENANT_ADMIN),
)


@dataclass(frozen=True, slots=True)
class RealErp:
    """A real Odoo for step 3 (6.6 amendment): its URL, database and the integration user's
    API key (sealed into the connection; never printed)."""

    url: str
    database: str
    api_key: str = field(repr=False)


async def seed(password: str, *, password_given: bool = False, erp: RealErp | None = None) -> int:
    settings = load_settings()
    master = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
    slug, name = master["tenant"]["slug"], master["tenant"]["name"]
    domain = master["tenant"]["ar_mailbox"].split("@", 1)[1]
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        if any(t.slug == slug for t in await list_active_tenants(sessions)):
            print(f"tenant {slug!r} already exists: nothing changed")
            return 0
        connector: ErpConnector = FakeErpConnector()
        if erp is not None:
            # The key is tried before anything is written: a refused key leaves no tenant.
            odoo = OdooConnector.connect(erp.url, erp.database, erp.api_key)
            try:
                print(f"erp check: {(await odoo.check()).detail}")
            except BaseException:
                await odoo.aclose()
                raise
            connector = odoo
        tid = uuid.uuid4()
        async with tenant_transaction(sessions, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :n)"),
                {"i": tid, "s": slug, "n": name},
            )
            hashed = hash_password(password)
            for login, display, role in PEOPLE:
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role, password_hash)"
                        " VALUES (:t, :e, :d, :r, :h)"
                    ),
                    {
                        "t": tid,
                        "e": f"{login}@{domain}",
                        "d": display,
                        "r": role.value,
                        "h": hashed,
                    },
                )
            await seed_default_limits(s, tid)
            # 2.4c: only statements for the tenant's own accounts are loaded.
            for account in master["tenant"]["bank_accounts"]:
                await register_bank_account(
                    s, tid, account["iban"], label=f"{account['statement_format']} (demo)"
                )
            if erp is None:
                conn = await create_connection(
                    s,
                    kms_from_settings(settings),
                    tenant_id=tid,
                    kind=ConnectionKind.ODOO,
                    display_name="Rimalcrest Odoo (demo)",
                    config={"url": "fake://corpus", "database": "rimalcrest"},
                    secret=secrets.token_urlsafe(16),
                )
                await create_connection(
                    s,
                    kms_from_settings(settings),
                    tenant_id=tid,
                    kind=ConnectionKind.GMAIL,
                    display_name="Rimalcrest AR mailbox (demo)",
                    config={"url": "fake://corpus", "mailbox": master["tenant"]["ar_mailbox"]},
                    secret=None,
                )
            else:
                conn = await create_connection(
                    s,
                    kms_from_settings(settings),
                    tenant_id=tid,
                    kind=ConnectionKind.ODOO,
                    display_name="Rimalcrest Odoo",
                    config={"url": erp.url, "database": erp.database},
                    secret=erp.api_key,
                )
        try:
            sync = await run_erp_sync(sessions, tid, conn.id, connector)
        finally:
            await connector.aclose()
        print(f"erp sync: {sync}")
        async with tenant_transaction(sessions, tid) as s:
            for c in master["customers"]:
                await s.execute(
                    text("UPDATE customers SET aliases = :a WHERE name = :n"),
                    {"a": c["aliases"], "n": c["name"]},
                )
            added = await load_past_disputes(s, tid, corpus_past_disputes())
        print(f"past disputes: {added} (make embed-backfill TENANT={slug} makes them searchable)")

        store = object_store_from_settings(settings)
        await store.ensure_bucket()
        redis = Redis.from_url(settings.redis_url.get_secret_value())
        providers = providers_from_settings(settings)
        try:
            gateway = build_gateway(settings, sessions, redis, providers)
            for item, r in await index_corpus_documents(sessions, gateway, store, tid):
                print(f"document {item.path.name}: {r.nodes} sections, depth {r.max_depth}")
        finally:
            for p in providers.values():
                await p.aclose()
            await redis.aclose()
        for path in sorted((CORPUS / "bank_statements").iterdir()):
            result = await ingest_bank_file(
                sessions,
                store,
                tenant_id=tid,
                file_name=path.name,
                data=path.read_bytes(),
                actor_type=ActorType.SYSTEM,
                actor_id=None,
            )
            print(
                f"bank file {path.name}: {result.line_count} lines, {result.credit_count} credits"
            )

        outcomes = await match_new_lines(sessions, tid)
        counts = {s.value: sum(o.status is s for o in outcomes) for s in BankLineStatus}
        print("matching:", {k: v for k, v in counts.items() if v})
        shown = "(the DEMO_PASSWORD you gave)" if password_given else password
        print(f"\nlog in at {settings.public_web_url} - tenant {slug} - password: {shown}")
        for login, _, role in PEOPLE:
            print(f"  {login}@{domain:<24} {role.value}")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Load the Rimalcrest demo tenant")
    parser.add_argument(
        "--password",
        help="the demo users' password, 15+ characters (default: DEMO_PASSWORD, else a random one)",
    )
    args = parser.parse_args()
    # 6.6: the cluster's seed Job passes it in the environment (from Secrets Manager), never
    # on a command line; a given password is never printed.
    given = args.password or os.environ.get("DEMO_PASSWORD") or None
    password = given or secrets.token_urlsafe(16)
    try:
        hash_password(password)  # the password policy (12.3), before anything is written
    except WeakPasswordError as exc:
        print(f"refused: {exc}")
        return 2
    return asyncio.run(seed(password, password_given=given is not None))


if __name__ == "__main__":
    sys.exit(main())
