"""The 2.3a proof on the real stack: kill the worker; the workflow carries on.

    make workflow-proof        (`make up` (Temporal included) + `make demo` first)

1. Start worker A (a separate process: `python -m cashflow.workflows.worker`).
2. Start `CashApplication` for one demo line waiting in `review`; wait until it is waiting.
3. **Kill worker A** (a hard kill, like a crash or a pulled plug: no clean shutdown).
4. With no worker running at all: Omar (controller) approves the proposal. Approval and the
   money move in one transaction, exactly as the API does (option A). Then the `line_changed`
   signal is sent; Temporal's server keeps it.
5. Start worker B, a fresh process with nothing in memory. It rebuilds the workflow from the
   server's history, handles the signal, sees the line `applied` and finishes.
6. Print the history: `line_state` ran once before the kill and once after the signal. The
   step done by worker A was **not** redone.

It changes the demo data (one line approved and applied); `make demo` resets it.
Run by hand on the laptop, never in CI.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import uuid
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDConflictPolicy

from cashflow.auth.approvals import Approver, approve
from cashflow.config import load_settings
from cashflow.db.enums import ActorType, ApprovalSubject, Role
from cashflow.matching.service import apply_proposal
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.bank import CashApplication, line_workflow_id
from cashflow.workflows.policies import WF_QUEUE
from cashflow.workflows.types import LineChanged, LineRef

DEMO_TENANT = "rimalcrest"
CONTROLLER_LIMIT = Decimal("250000")


def start_worker(name: str) -> subprocess.Popen[bytes]:
    print(f"  starting worker {name} ...")
    return subprocess.Popen(
        [sys.executable, "-m", "cashflow.workflows.worker"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def pick_line(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A review line whose proposal Omar may approve: (line, proposal, omar)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        row = (
            await s.execute(
                text(
                    "SELECT l.id AS line, a.proposal_id AS proposal, sum(a.amount) AS total"
                    " FROM bank_lines l JOIN payment_allocations a ON a.bank_line_id = l.id"
                    " WHERE l.status = 'review' AND a.status = 'pending_review'"
                    " GROUP BY l.id, a.proposal_id, l.value_date HAVING sum(a.amount) <= :cap"
                    " ORDER BY l.value_date LIMIT 1"
                ),
                {"cap": CONTROLLER_LIMIT},
            )
        ).one_or_none()
        omar = await s.scalar(
            text("SELECT id FROM users WHERE role = 'controller' ORDER BY email LIMIT 1")
        )
    if row is None or omar is None:
        sys.exit("no demo line waiting in review: run `make demo` first")
    print(f"  line {row.line}: proposal AED {row.total:,.2f}, waiting for a person")
    return row.line, row.proposal, omar


async def main() -> None:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenants = [t for t in await list_active_tenants(sessions) if t.slug == DEMO_TENANT]
        if not tenants:
            sys.exit("the demo tenant isn't there: run `make demo` first")
        tenant_id = tenants[0].tenant_id
        client = await Client.connect(
            settings.temporal_address, namespace=settings.temporal_namespace
        )
        line_id, proposal_id, omar = await pick_line(sessions, tenant_id)

        print("1. worker A")
        worker_a = start_worker("A")
        handle = await client.start_workflow(
            CashApplication.run,
            LineRef(str(tenant_id), str(line_id)),
            id=line_workflow_id(str(tenant_id), str(line_id)),
            task_queue=WF_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        print(f"2. started {handle.id}")
        async with asyncio.timeout(60):
            while True:
                try:
                    if await handle.query(CashApplication.status) == "review":
                        break
                except Exception:  # noqa: S110  (no worker yet to answer the query)
                    pass
                await asyncio.sleep(0.5)
        print("   the workflow is waiting for a decision")

        print("3. KILL worker A (hard kill, no shutdown)")
        worker_a.kill()
        worker_a.wait()

        print("4. no worker running: Omar approves (approval + money: one transaction)")
        async with tenant_transaction(sessions, tenant_id) as s:
            who = Approver(user_id=omar, tenant_id=tenant_id, role=Role.CONTROLLER)
            await approve(s, who, ApprovalSubject.PAYMENT_PROPOSAL, proposal_id)
            await apply_proposal(
                s, tenant_id, proposal_id, actor_type=ActorType.USER, actor_id=omar
            )
        await handle.signal(CashApplication.line_changed, LineChanged(f"proof-{uuid.uuid4()}"))
        desc = await handle.describe()
        print(
            f"   signal sent; the server still has the workflow: {desc.status and desc.status.name}"
        )
        if desc.status is not WorkflowExecutionStatus.RUNNING:
            sys.exit("PROOF FAILED: the workflow isn't running any more")

        print("5. worker B (fresh process, empty memory)")
        began = time.monotonic()
        worker_b = start_worker("B")
        try:
            async with asyncio.timeout(120):
                result = await handle.result()
        finally:
            worker_b.terminate()
            worker_b.wait()
        print(f"   finished: {result!r} after {time.monotonic() - began:.1f} s")

        print("6. the history")
        history = await handle.fetch_history()
        names = [
            e.activity_task_scheduled_event_attributes.activity_type.name
            for e in history.events
            if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
        ]
        signals = sum(
            e.event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_SIGNALED for e in history.events
        )
        print(f"   {len(history.events)} events; activities in order: {names}; signals: {signals}")
        print(f"   see it at http://localhost:8233/namespaces/default/workflows/{handle.id}")
        ok = result == "applied" and names == ["line_state", "line_state"]
        print("PROOF OK" if ok else "PROOF FAILED")
        if not ok:
            sys.exit(1)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
