"""Demo data for the 4.4 MCP walkthrough's two negatives (dev only; `make mcp-demo`).

    make mcp-demo p=Demo-Rimalcrest-2026   (after make demo; make up-lite first)

1. **A viewer** in the demo tenant: `vera@<demo domain>` (role viewer, the demo password):
   signed in as her, the consent screen marks `mcp:propose` as not usable, and Claude's
   `propose_reminder` is refused by the tool.
2. **A second tenant** `othertrading` with one customer, **Desert Pearl Trading LLC**, one
   overdue invoice (OT-2026-0001, AED 12,500.00) and one controller `bob@othertrading.example`
   (the demo password). Signed in to Claude as omar (Rimalcrest), "What does Desert Pearl owe
   us?" finds nothing: the tenant comes from omar's token, never from the question.

Safe to run again: an existing viewer or tenant is left as it is. Never in prod.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.auth.approvals import seed_default_limits
from cashflow.auth.passwords import WeakPasswordError, hash_password
from cashflow.config import REPO_ROOT, AppEnv, load_settings
from cashflow.crm.holds import uae_today
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

OTHER_SLUG = "othertrading"
OTHER_NAME = "Other Trading FZE"


async def run(password: str) -> int:
    settings = load_settings()
    if settings.app_env is AppEnv.PROD:
        print("make mcp-demo is for the laptop only")
        return 2
    master = json.loads((REPO_ROOT / "corpus" / "master_data.json").read_text(encoding="utf-8"))
    slug = master["tenant"]["slug"]
    domain = master["tenant"]["ar_mailbox"].split("@", 1)[1]
    hashed = hash_password(password)
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenants = {t.slug: t.tenant_id for t in await list_active_tenants(sessions)}
        if slug not in tenants:
            print(f"no tenant {slug!r}: run make demo first")
            return 1
        async with tenant_transaction(sessions, tenants[slug]) as s:
            added = await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role, password_hash)"
                    " VALUES (:t, :e, 'Vera Thomas', 'viewer', :h)"
                    " ON CONFLICT (tenant_id, email) DO NOTHING"
                ),
                {"t": tenants[slug], "e": f"vera@{domain}", "h": hashed},
            )
        print(f"viewer vera@{domain}: {'added' if added.rowcount else 'already there'}")  # type: ignore[attr-defined]

        if OTHER_SLUG in tenants:
            print(f"tenant {OTHER_SLUG}: already there")
            return 0
        tid = uuid.uuid4()
        today = uae_today()
        async with tenant_transaction(sessions, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :n)"),
                {"i": tid, "s": OTHER_SLUG, "n": OTHER_NAME},
            )
            await s.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role, password_hash)"
                    " VALUES (:t, 'bob@othertrading.example', 'Bob Other', 'controller', :h)"
                ),
                {"t": tid, "h": hashed},
            )
            await seed_default_limits(s, tid)
            customer = (
                await s.execute(
                    text(
                        "INSERT INTO customers (tenant_id, erp_id, code, name, name_normalised,"
                        " payment_terms_days) VALUES (:t, 'ot-1', 'desertpearl',"
                        " 'Desert Pearl Trading LLC', 'desert pearl trading', 30) RETURNING id"
                    ),
                    {"t": tid},
                )
            ).scalar_one()
            await s.execute(
                text(
                    "INSERT INTO invoices (tenant_id, customer_id, erp_id, number, issue_date,"
                    " due_date, currency, total_amount, open_amount, status) VALUES (:t, :c,"
                    " 'ot-inv-1', 'OT-2026-0001', :issued, :due, 'AED', 12500.00, 12500.00,"
                    " 'open')"
                ),
                {
                    "t": tid,
                    "c": customer,
                    "issued": today - dt.timedelta(days=50),
                    "due": today - dt.timedelta(days=20),
                },
            )
        print(f"tenant {OTHER_SLUG}: added (Desert Pearl Trading LLC, OT-2026-0001 AED 12,500.00)")
        print("  bob@othertrading.example  controller  (the same password)")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--password", required=True)
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.password))
    except WeakPasswordError as exc:
        print(f"refused: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
