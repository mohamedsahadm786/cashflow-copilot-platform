"""How the upload API hands a loaded bank file over to matching (`WORKFLOWS_BACKEND`).

    inline    match_new_lines() inside the request (1.9 behaviour: tests, the demo, up-lite)
    temporal  start `BankStatementIngest` and wait up to 20 s for its answer

With Temporal the API only **starts** the work: the rules run on an `io` worker, and the
request waits for the summary because the rules take milliseconds. If the workers are busy
or down, the request still answers after 20 s with `matching: "running"`; nothing is lost,
since the workflow is already recorded and runs as soon as a worker is free. The workflow id
`{t}:bank:{sha256}` makes the start safe to repeat: a second start joins the first run.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy

from cashflow.bankfiles.ingest import IngestResult
from cashflow.db.enums import BankLineStatus
from cashflow.matching.service import match_new_lines
from cashflow.workflows.bank import BankStatementIngest, statement_workflow_id
from cashflow.workflows.policies import WF_QUEUE
from cashflow.workflows.types import StatementRef

WAIT_FOR_SUMMARY_S = 20.0


@dataclass(frozen=True, slots=True)
class MatchCounts:
    matching: Literal["done", "running"]
    auto_applied: int = 0
    review: int = 0
    unmatched: int = 0
    workflow_id: str | None = None


class BankMatcher(Protocol):
    async def match(self, tenant_id: uuid.UUID, loaded: IngestResult) -> MatchCounts: ...


class InlineMatcher:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessionmaker

    async def match(self, tenant_id: uuid.UUID, loaded: IngestResult) -> MatchCounts:
        outcomes = await match_new_lines(self._sessions, tenant_id)

        def n(status: BankLineStatus) -> int:
            return sum(o.status is status for o in outcomes)

        return MatchCounts(
            "done",
            n(BankLineStatus.AUTO_APPLIED),
            n(BankLineStatus.REVIEW),
            n(BankLineStatus.UNMATCHED),
        )


class TemporalMatcher:
    def __init__(self, client: Client, wait_s: float = WAIT_FOR_SUMMARY_S) -> None:
        self._client, self._wait_s = client, wait_s

    async def match(self, tenant_id: uuid.UUID, loaded: IngestResult) -> MatchCounts:
        workflow_id = statement_workflow_id(str(tenant_id), loaded.sha256)
        handle = await self._client.start_workflow(
            BankStatementIngest.run,
            StatementRef(str(tenant_id), str(loaded.statement_id)),
            id=workflow_id,
            task_queue=WF_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        try:
            summary = await asyncio.wait_for(handle.result(), self._wait_s)
        except TimeoutError:
            return MatchCounts("running", workflow_id=workflow_id)
        return MatchCounts(
            "done", summary.auto_applied, summary.review, summary.unmatched, workflow_id
        )
