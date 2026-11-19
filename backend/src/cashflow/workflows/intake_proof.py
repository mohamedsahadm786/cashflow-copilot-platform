"""The 2.3c proof on the real stack: a file dropped in the bank folder is loaded and matched by
the schedule, with nobody clicking anything.

    make intake-proof        (`make up` + `make demo` first; Temporal included)

1. Start the worker; create (or update) the demo tenant's schedules (`make schedules`).
2. Write a new MT940 into `var/bank_drop/rimalcrest/`: one payment that pays an open demo
   invoice exactly, its customer and invoice number in the reference (rule R1, 0.99).
3. Trigger the bank-poll schedule now instead of waiting up to 10 min (the same action the
   timer runs: `--wait` waits for the timer instead).
4. Check: the file moved to `processed/`, the statement is in the database, the line was
   auto-applied, and the invoice is paid.
5. Trigger the ERP-sync schedule: its run completes (the demo ERP is the corpus in memory).

It changes the demo data (one more statement, one invoice paid); `make demo` resets it.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.client import Client

from cashflow.config import load_settings
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.proof import DEMO_TENANT, start_worker
from cashflow.workflows.schedules import ensure_schedules

DEMO_ACCOUNT = "AE070330000110123456001/AED"


def mt940(day: dt.date, amount: Decimal, reference: str, seq: str) -> str:
    """A one-payment MT940 in the corpus's layout (opening + payment = closing)."""
    d, opening = day.strftime("%y%m%d"), Decimal("1000000.00")

    def money(x: Decimal) -> str:
        return f"{x:.2f}".replace(".", ",")

    return "\n".join(
        [
            f":20:STMT{seq}",
            f":25:{DEMO_ACCOUNT}",
            ":28C:00099/00001",
            f":60F:C{d}AED{money(opening)}",
            f":61:{d}{d[2:]}C{money(amount)}NTRFNONREF//{seq[-10:]}",
            f":86:{reference}",
            f":62F:C{d}AED{money(opening + amount)}",
            "-",
            "",
        ]
    )


async def wait_for(check: Callable[[], Awaitable[bool]], what: str, seconds: float = 120) -> float:
    began = time.monotonic()
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(1)
    took = time.monotonic() - began
    print(f"   {what} ({took:.0f} s)")
    return took


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait", action="store_true", help="wait for the 10-min timer")
    args = parser.parse_args()
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    worker = None
    try:
        tenants = [t for t in await list_active_tenants(sessions) if t.slug == DEMO_TENANT]
        if not tenants:
            sys.exit("the demo tenant isn't there: run `make demo` first")
        tenant_id = tenants[0].tenant_id
        client = await Client.connect(
            settings.temporal_address, namespace=settings.temporal_namespace
        )

        print("1. the worker, and the schedules")
        worker = start_worker("W")
        for schedule_id, what in (await ensure_schedules(client, sessions)).items():
            if schedule_id.startswith(str(tenant_id)):
                print(f"   {what:8} {schedule_id}")

        print("2. a new bank file in the drop folder")
        async with tenant_transaction(sessions, tenant_id) as s:
            inv = (
                await s.execute(
                    text(
                        "SELECT i.id, i.number, i.open_amount, c.name FROM invoices i"
                        " JOIN customers c ON c.id = i.customer_id"
                        " WHERE i.status = 'open' AND i.open_amount = i.total_amount"
                        " AND NOT EXISTS (SELECT 1 FROM payment_allocations a"
                        "   WHERE a.invoice_id = i.id) ORDER BY i.number LIMIT 1"
                    )
                )
            ).one()
        seq = dt.datetime.now(dt.UTC).strftime("%y%m%d%H%M%S%f")
        folder = settings.bank_drop_dir / DEMO_TENANT
        folder.mkdir(parents=True, exist_ok=True)
        name = f"proof_{seq}.mt940"
        reference = f"TT TRF - {inv.name} - {inv.number}"
        (folder / name).write_text(
            mt940(dt.datetime.now(dt.UTC).date(), inv.open_amount, reference, seq), encoding="utf-8"
        )
        print(f"   {name}: AED {inv.open_amount:,.2f}, '{reference}'")

        print("3. the bank-poll schedule")
        poll = client.get_schedule_handle(f"{tenant_id}:sched:bank-poll")
        if not args.wait:
            await poll.trigger()
            print("   triggered now (the 10-min timer runs the same action)")

        async def processed() -> bool:
            return (folder / "processed" / name).exists()

        await wait_for(processed, "the file was loaded and moved to processed/", 720)

        async def matched() -> bool:
            async with tenant_transaction(sessions, tenant_id) as s:
                row = (
                    await s.execute(
                        text(
                            "SELECT l.status, i.status AS invoice FROM bank_lines l"
                            " JOIN bank_statements b ON b.id = l.statement_id"
                            " JOIN invoices i ON i.id = :inv"
                            " WHERE b.file_name = :f AND l.direction = 'credit'"
                        ),
                        {"f": name, "inv": inv.id},
                    )
                ).one_or_none()
            return row is not None and row.status == "auto_applied" and row.invoice == "paid"

        await wait_for(matched, f"the line was auto-applied and {inv.number} is paid", 60)

        print("4. the ERP-sync schedule")
        erp_ids = [
            sid
            for sid in await ensure_schedules(client, sessions)
            if sid.startswith(f"{tenant_id}:sched:erp-sync")
        ]
        erp = client.get_schedule_handle(erp_ids[0])
        await erp.trigger()

        async def synced() -> bool:
            actions = (await erp.describe()).info.recent_actions
            if not actions:
                return False
            run_id = actions[-1].action.workflow_id  # type: ignore[attr-defined]
            desc = await client.get_workflow_handle(run_id).describe()
            return desc.status is not None and desc.status.name == "COMPLETED"

        await wait_for(synced, "an ErpSync run completed", 120)
        print("PROOF OK")
    finally:
        if worker is not None:
            worker.kill()
            worker.wait()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
