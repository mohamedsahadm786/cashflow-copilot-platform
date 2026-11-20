"""The 2.3b proof on the real stack: an approval ends its workflow with nobody signalling by hand.

    make events-proof        (`make up` + `make demo` first; Temporal included)

1. Start the worker and the event bus (poller + signaller) as separate processes.
2. Line 1: start its `CashApplication`; Omar approves (approval + money, one transaction, as
   the API does). **No signal is sent by this script**: the outbox row → the poller → the
   signaller → Temporal → the workflow re-reads the line and ends.
3. **Kill the event bus** (hard). Line 2: start its workflow, Omar approves: the events wait
   in the outbox, nothing is lost.
4. Start a new event bus: it picks up the waiting events and line 2's workflow ends too.
5. Check: every `ar.payment.applied` of the two proposals has exactly one `done` delivery
   and one inbox row **per consumer** (signaller, erp-writer): nothing doubled.

It changes the demo data (two lines approved and applied); `make demo` resets it.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy

from cashflow.auth.approvals import Approver, approve
from cashflow.config import load_settings
from cashflow.db.enums import ActorType, ApprovalSubject, Role
from cashflow.matching.service import apply_proposal
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.bank import CashApplication, line_workflow_id
from cashflow.workflows.policies import WF_QUEUE
from cashflow.workflows.proof import DEMO_TENANT, pick_line
from cashflow.workflows.types import LineRef


def start(module: str, name: str) -> subprocess.Popen[bytes]:
    print(f"  starting {name} ...")
    return subprocess.Popen(  # noqa: S603  (our own modules, fixed names)
        [sys.executable, "-m", module], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def stop(proc: subprocess.Popen[bytes]) -> None:
    proc.kill()
    proc.wait()


async def follow(
    client: Client, tenant_id: uuid.UUID, line_id: uuid.UUID
) -> WorkflowHandle[CashApplication, str]:
    handle = await client.start_workflow(
        CashApplication.run,
        LineRef(str(tenant_id), str(line_id)),
        id=line_workflow_id(str(tenant_id), str(line_id)),
        task_queue=WF_QUEUE,
        id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
    )
    async with asyncio.timeout(60):
        while True:
            try:
                if await handle.query(CashApplication.status) == "review":
                    return handle
            except Exception:  # noqa: S110  (the worker is still starting)
                pass
            await asyncio.sleep(0.5)


async def approve_and_apply(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    proposal_id: uuid.UUID,
    omar: uuid.UUID,
) -> None:
    async with tenant_transaction(sessions, tenant_id) as s:
        who = Approver(user_id=omar, tenant_id=tenant_id, role=Role.CONTROLLER)
        await approve(s, who, ApprovalSubject.PAYMENT_PROPOSAL, proposal_id)
        await apply_proposal(s, tenant_id, proposal_id, actor_type=ActorType.USER, actor_id=omar)


async def ends(handle: WorkflowHandle[CashApplication, str], began: float) -> str:
    async with asyncio.timeout(60):
        result = await handle.result()
    print(f"   the workflow ended by itself: {result!r} after {time.monotonic() - began:.1f} s")
    return result


async def main() -> None:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    worker = bus = None
    try:
        tenants = [t for t in await list_active_tenants(sessions) if t.slug == DEMO_TENANT]
        if not tenants:
            sys.exit("the demo tenant isn't there: run `make demo` first")
        tenant_id = tenants[0].tenant_id
        client = await Client.connect(
            settings.temporal_address, namespace=settings.temporal_namespace
        )
        print("1. the worker and the event bus")
        worker = start("cashflow.workflows.worker", "the worker")
        bus = start("cashflow.events.run", "the event bus")

        print("2. line 1: approve, and nobody signals by hand")
        line1, proposal1, omar = await pick_line(sessions, tenant_id)
        handle1 = await follow(client, tenant_id, line1)
        began = time.monotonic()
        await approve_and_apply(sessions, tenant_id, proposal1, omar)
        result1 = await ends(handle1, began)

        print("3. KILL the event bus; line 2 is approved while it is down")
        stop(bus)
        line2, proposal2, _ = await pick_line(sessions, tenant_id)
        handle2 = await follow(client, tenant_id, line2)
        await approve_and_apply(sessions, tenant_id, proposal2, omar)
        await asyncio.sleep(3)
        desc = await handle2.describe()
        print(
            f"   3 s later, with no bus: the workflow is still {desc.status and desc.status.name}"
        )

        print("4. a new event bus")
        began = time.monotonic()
        bus = start("cashflow.events.run", "the event bus")
        result2 = await ends(handle2, began)

        print("5. nothing lost, nothing doubled")
        async with tenant_transaction(sessions, tenant_id) as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT o.id, d.consumer, d.status, d.attempts,"
                        " (SELECT count(*) FROM inbox i"
                        "  WHERE i.event_id = o.id AND i.consumer = d.consumer) AS inbox"
                        " FROM outbox o JOIN event_deliveries d ON d.event_id = o.id"
                        " WHERE o.event_type = 'ar.payment.applied'"
                        " AND o.payload->>'proposal_id' IN (:p1, :p2)"
                    ),
                    {"p1": str(proposal1), "p2": str(proposal2)},
                )
            ).all()
        for r in rows:
            print(
                f"   event {r.id}: delivery {r.status}, attempts {r.attempts}, inbox rows {r.inbox}"
            )
        ok = (
            result1 == result2 == "applied"
            and len(rows) >= 2
            and all(r.status == "done" and r.inbox == 1 for r in rows)
        )
        print("PROOF OK" if ok else "PROOF FAILED")
        if not ok:
            sys.exit(1)
    finally:
        for proc in (bus, worker):
            if proc is not None:
                stop(proc)
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
