# ruff: noqa: T201  (a CI load: it prints)
"""Runs inside a backend container: asks the REAL worker-agents (its `llm` queue) to embed every
past dispute of a company, several rounds, as the dispute workflow does.

    python embed_load.py <tenant id> <rounds>

Each round first deletes the vectors, so the model works every time. Needs DATABASE_URL (the
app's own role: row-level security applies to this script too).
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import timedelta

from temporalio import workflow
from temporalio.client import Client
from temporalio.worker import UnsandboxedWorkflowRunner, Worker


@workflow.defn
class EmbedAll:
    @workflow.run
    async def run(self, tenant_id: str, disputes: list[str]) -> list[str]:
        answers = await asyncio.gather(
            *(
                workflow.execute_activity(
                    "embed_dispute",
                    {"tenant_id": tenant_id, "dispute_id": d},
                    task_queue="llm",
                    start_to_close_timeout=timedelta(minutes=10),
                )
                for d in disputes
            )
        )
        return [str(a["outcome"]) for a in answers]


async def main() -> None:
    import asyncpg

    tenant, rounds = sys.argv[1], int(sys.argv[2])
    url = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    client = await Client.connect("temporal:7233")
    db = await asyncpg.connect(url)
    await db.execute("SELECT set_config('app.tenant_id', $1, false)", tenant)
    ids = [str(r["id"]) for r in await db.fetch("SELECT id FROM disputes")]
    embedded = 0
    async with Worker(
        client, task_queue="ci-load", workflows=[EmbedAll], workflow_runner=UnsandboxedWorkflowRunner()
    ):
        for n in range(rounds):
            await db.execute("DELETE FROM embeddings")
            await db.execute("UPDATE disputes SET notes = notes || $1", f" Round {n}.")
            got = await client.execute_workflow(
                EmbedAll.run, args=[tenant, ids], id=f"ci-load-{uuid.uuid4()}", task_queue="ci-load"
            )
            embedded += got.count("embedded")
            print(f"round {n + 1}: {sorted(set(got))}", flush=True)
    await db.close()
    print(f"embedded {embedded} texts ({len(ids)} disputes, {rounds} rounds)")


if __name__ == "__main__":
    asyncio.run(main())
