"""Get the demo tenant ready for the LIVE Demo 3 (phase 3.10), after `make demo`.

    make demo-live p=Demo-Rimalcrest-2026      (= make demo, then this; make up first)

Demo 3 runs on the real workers with live models: a real Gmail email → push → `MailboxSync`
→ `EmailIngest` → `DisputeTriage` → a person → `CreditNoteSaga`. This tool only prepares
the tenant, **at $0** (every model step here is a replay, whatever `LLM_MODE` says), and
then prints what the presenter does next. It is not part of the live path: it runs no
workflow and no agent, and `make demo-disputes` / `make demo-saga` are never called.

What it does, each step safe to run again:
1. **The seeded fake mailbox becomes send-only** (`"inbound": false`,
   `cashflow.sync.connections`): no schedule syncs it, `mail_list_new` lists nothing for
   it, so its 110 corpus emails never meet a live model. It still sends: the reply a person
   approves lands in its outbox, `var/sent_mail/{tenant}/` (the real Gmail mailbox can only
   read until `gmail.send`, M4). It is the tenant's oldest mailbox, which is the one that
   sends replies (`mailbox_opener`). Audited `connection.send_only`.
2. **Stale schedules are deleted** (`prune_schedules`): `make demo` re-created the tenant
   with a new id, so every schedule of the old one (the open `ErpSync` item) points at
   nothing; and a send-only mailbox has none. Nothing is created.
3. **What the dispute agent reads exists** (replay, $0): the past disputes are indexed for
   `find_similar_cases` (FTS + their recorded vectors); the MSAs and policies have their
   section trees (`make demo` indexed them; indexed again only if missing); Al Noor's MSA
   has §7.3 "Damaged Goods Claims" and §7.4 "Quantity Discrepancies"; the demo invoices
   are open in our copy of the ERP.
4. **The ERP the saga writes to** is the tenant's Odoo connection: `fake://corpus` on the
   laptop (the fake ERP, in the worker's memory), never a live Odoo unless one is connected.

`make demo` empties the database, so it also deletes a Gmail connection made before it:
`make gmail-connect` comes **after** `make demo-live` (the printed next steps say so).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from dataclasses import dataclass, field

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.client import Client
from temporalio.service import RPCError

from cashflow.audit import log as audit
from cashflow.config import Settings, load_settings
from cashflow.db.enums import (
    ActorType,
    ConnectionKind,
    ConnectionStatus,
    DocumentKind,
    InvoiceStatus,
    LlmMode,
)
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.documents import Document, DocumentNode
from cashflow.db.models.integrations import Connection
from cashflow.documents.corpus import index_corpus_documents
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.llm.types import FixtureMissing
from cashflow.search.index import index_tenant
from cashflow.storage.objects import object_store_from_settings
from cashflow.sync.connections import INBOUND_KEY, MAIL_KINDS, receives_mail
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.schedules import prune_schedules

# The demo's customer and the invoices the three Demo 3 emails name (docs/demo/DEMO_M3.md;
# corpus/odoo_seeds/invoices.json: open, untouched by the seeded bank files).
DEMO_CUSTOMER = "Al Noor Medical Supplies"
DEMO_INVOICES = ("INV-2026-0080", "INV-2026-0079", "INV-2026-0076")
NEEDED_SECTIONS = ("7.3", "7.4")
TEMPORAL_TIMEOUT_S = 10.0


@dataclass
class Readiness:
    problems: list[str] = field(default_factory=list)

    def fail(self, what: str) -> None:
        self.problems.append(what)
        print(f"  PROBLEM: {what}")


def replay_settings(settings: Settings) -> Settings:
    """Whatever the shell or `.env` says: this tool never calls a model."""
    return settings.model_copy(update={"llm_mode": LlmMode.REPLAY})


# ------------------------------------------------------------------ 1. the fake mailbox
async def make_fake_mailboxes_send_only(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> list[str]:
    """Every `fake://` mailbox of the tenant → send-only. Returns the ones changed now."""
    changed = []
    async with tenant_transaction(sessions, tenant_id) as s:
        rows = (
            await s.scalars(
                select(Connection)
                .where(
                    Connection.kind.in_(sorted(MAIL_KINDS)),
                    Connection.status != ConnectionStatus.DISABLED,
                )
                .order_by(Connection.created_at)
                .with_for_update()
            )
        ).all()
        for c in rows:
            if not str(c.config.get("url", "")).startswith("fake://") or not receives_mail(
                c.config
            ):
                continue
            c.config = {**c.config, INBOUND_KEY: False}  # a new dict: JSONB change tracked
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="connection.send_only",
                subject_type="connection",
                subject_id=c.id,
                details={"display_name": c.display_name, "via": "make demo-live"},
            )
            changed.append(c.display_name)
    return changed


async def mailboxes(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> list[tuple[str, str, bool]]:
    """(name, kind of url, receives) per mailbox that isn't disabled, oldest first."""
    async with tenant_transaction(sessions, tenant_id) as s:
        rows = (
            await s.execute(
                select(Connection.display_name, Connection.config)
                .where(
                    Connection.kind.in_(sorted(MAIL_KINDS)),
                    Connection.status != ConnectionStatus.DISABLED,
                )
                .order_by(Connection.created_at)
            )
        ).all()
    return [
        (
            name,
            "fake" if str(config.get("url", "")).startswith("fake://") else "gmail",
            receives_mail(config),
        )
        for name, config in rows
    ]


# ------------------------------------------------------------------ 3. what the agent reads
async def check_erp(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, ready: Readiness
) -> None:
    async with tenant_transaction(sessions, tenant_id) as s:
        erps = (
            await s.execute(
                select(Connection.display_name, Connection.config).where(
                    Connection.kind == ConnectionKind.ODOO,
                    Connection.status != ConnectionStatus.DISABLED,
                )
            )
        ).all()
    if len(erps) != 1:
        ready.fail(f"{len(erps)} ERP connections (expected 1: run make demo)")
        return
    name, config = erps[0]
    url = str(config.get("url", ""))
    if url.startswith("fake://"):
        print(f"ERP: {name} = the fake ERP ({url}); the saga's credit note is written there")
    else:
        print(f"ERP: {name} = a REAL Odoo ({url}): the saga would create a real credit note")
        ready.fail("the ERP connection is not the fake ERP")


async def check_invoices(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, ready: Readiness
) -> None:
    async with tenant_transaction(sessions, tenant_id) as s:
        rows = (
            await s.execute(
                select(Invoice.number, Invoice.open_amount, Invoice.status, Customer.name)
                .join(Customer, Customer.id == Invoice.customer_id)
                .where(Invoice.number.in_(DEMO_INVOICES))
                .order_by(Invoice.number)
            )
        ).all()
    found = {r.number: r for r in rows}
    for number in DEMO_INVOICES:
        r = found.get(number)
        if r is None:
            ready.fail(f"invoice {number} is not in our copy of the ERP")
        elif r.name != DEMO_CUSTOMER or r.status is not InvoiceStatus.OPEN:
            ready.fail(f"invoice {number}: {r.name}, {r.status.value} (expected open, Al Noor)")
        else:
            print(f"invoice {number}: {r.name}, open AED {r.open_amount:,.2f}")


async def check_documents(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    settings: Settings,
    tenant_id: uuid.UUID,
    ready: Readiness,
) -> None:
    async def counts() -> tuple[int, int, set[str]]:
        async with tenant_transaction(sessions, tenant_id) as s:
            msas = await s.scalar(
                select(func.count()).select_from(Document).where(Document.kind == DocumentKind.MSA)
            )
            policies = await s.scalar(
                select(func.count())
                .select_from(Document)
                .where(Document.kind == DocumentKind.POLICY)
            )
            sections = set(
                (
                    await s.scalars(
                        select(DocumentNode.section_no)
                        .join(Document, Document.id == DocumentNode.document_id)
                        .join(Customer, Customer.id == Document.customer_id)
                        .where(Customer.name == DEMO_CUSTOMER)
                    )
                ).all()
            )
        return int(msas or 0), int(policies or 0), sections

    msas, policies, sections = await counts()
    if not msas or not policies or not sections:
        print("documents: indexing the MSAs and policies (replay, $0)")
        store = object_store_from_settings(settings)
        await store.ensure_bucket()
        await index_corpus_documents(sessions, gateway, store, tenant_id)
        msas, policies, sections = await counts()
    print(f"documents: {msas} MSAs, {policies} policies with section trees (for find_clause)")
    missing = [n for n in NEEDED_SECTIONS if n not in sections]
    if missing:
        ready.fail(f"{DEMO_CUSTOMER}'s MSA has no section {', '.join(missing)}")
    else:
        print(f"  {DEMO_CUSTOMER}'s MSA: sections {', '.join(NEEDED_SECTIONS)} present")


# ------------------------------------------------------------------ the command
def next_steps(slug: str) -> str:
    return f"""
Next (docs/demo/DEMO_M3.md, "Before recording"):
  1. cloudflared tunnel --url http://localhost:8000   -> a new https://<random>.trycloudflare.com
     .env: GMAIL_PUSH_AUDIENCE=https://<random>.trycloudflare.com/webhooks/gmail
     Google Cloud console: Pub/Sub -> Subscriptions -> gmail-push-to-webhook -> Edit:
     endpoint URL and audience = that same URL (docs/runbooks/gmail.md section 2).
  2. make gmail-connect TENANT={slug} MAILBOX=<the test inbox>
       TOPIC=projects/<project-id>/topics/gmail-push   (one line)
     (make demo emptied the database, so the Gmail connection is made again, after this tool)
  3. .env: DEMO_SENDER_EMAIL=<your own sending address>, then
     make demo-contact TENANT={slug} CUSTOMER=alnoormedical NAME="<your name>"
  4. The five processes with WORKFLOWS_BACKEND=temporal and LLM_MODE=live (DEMO_M3.md)."""


async def run(slug: str) -> int:
    settings = replay_settings(load_settings())
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    ready = Readiness()
    try:
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}: run make demo first")
            return 2
        tid = tenant.tenant_id
        print(f"tenant {slug} ({tid}); models: replay ($0)")

        changed = await make_fake_mailboxes_send_only(sessions, tid)
        for name in changed:
            print(f"mailbox {name}: now send-only (never synced; its outbox takes the replies)")
        for name, kind, receives in await mailboxes(sessions, tid):
            print(f"mailbox {name}: {kind}, {'receives' if receives else 'send-only'}")

        try:
            client = await asyncio.wait_for(
                Client.connect(settings.temporal_address, namespace=settings.temporal_namespace),
                TEMPORAL_TIMEOUT_S,
            )
            gone = await prune_schedules(client, sessions)
            print(f"schedules: {len(gone)} stale one(s) deleted")
            for schedule_id in gone:
                print(f"  deleted {schedule_id}")
        except (TimeoutError, RuntimeError, OSError, RPCError) as exc:
            why = type(exc).__name__
            ready.fail(f"Temporal not reachable at {settings.temporal_address} ({why}): make up")

        gateway = build_gateway(settings, sessions, redis, providers={})
        try:
            indexed = await index_tenant(sessions, gateway, tid)
        except FixtureMissing:
            ready.fail("a past dispute has no recorded vector (replay): make embed-backfill")
        else:
            d = indexed["disputes"]
            print(
                f"past disputes searchable: embedded {d.embedded}, reused {d.reused},"
                f" unchanged {d.unchanged} (find_similar_cases)"
            )
        try:
            await check_documents(sessions, gateway, settings, tid, ready)
        except FixtureMissing:
            ready.fail("a document summary has no recording (replay): make index-documents")
        await check_erp(sessions, tid, ready)
        await check_invoices(sessions, tid, ready)

        if ready.problems:
            print(f"\nNOT READY: {len(ready.problems)} problem(s) above")
            return 1
        print("\nready for the live demo (nothing was sent to a model)")
        print(next_steps(slug))
        return 0
    finally:
        await redis.aclose()
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare the demo tenant for the live Demo 3")
    parser.add_argument("--tenant", default="rimalcrest")
    return asyncio.run(run(parser.parse_args().tenant))


if __name__ == "__main__":
    sys.exit(main())
