"""How the API hands work to the workflows (`WORKFLOWS_BACKEND`): a loaded bank file's
matching, and (3.1a) a mailbox push.

    inline    match_new_lines() inside the request (1.9 behaviour: tests, the demo, up-lite)
    temporal  start `BankStatementIngest` and wait up to 20 s for its answer

With Temporal the API only **starts** the work: the rules run on an `io` worker, and the
request waits for the summary because the rules take milliseconds. If the workers are busy
or down, the request still answers after 20 s with `matching: "running"`; nothing is lost,
since the workflow is already recorded and runs as soon as a worker is free. The workflow id
`{t}:bank:{sha256}` makes the start safe to repeat: a second start joins the first run.

A Gmail push becomes a `changed` signal to the mailbox's `MailboxSync` (signal-with-start);
with the inline backend there is nothing to signal, so it is only logged.

P2-11: an uploaded contract or policy is indexed by `DocumentIndex` (temporal: started, not
waited for; the Documents tab shows its status) or, inline, inside the request (tests,
`make up-lite`), as a bank file is matched there.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy

from cashflow.bankfiles.ingest import IngestResult
from cashflow.db.enums import BankLineStatus
from cashflow.documents import uploads
from cashflow.llm.gateway import LlmGateway
from cashflow.matching.service import match_new_lines
from cashflow.storage.objects import ObjectStore
from cashflow.workflows.bank import BankStatementIngest, statement_workflow_id
from cashflow.workflows.documents import DocumentIndex, document_workflow_id
from cashflow.workflows.mail import MailboxSync, mailsync_workflow_id
from cashflow.workflows.policies import WF_QUEUE
from cashflow.workflows.types import DocumentUploadRef, MailSyncRef, StatementRef

log = logging.getLogger(__name__)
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


# ------------------------------------------------------------------ the mailbox push (3.1a)


class MailSyncStarter(Protocol):
    """What the Gmail webhook calls once a push is accepted: "this mailbox changed"."""

    async def changed(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID, history_id: str
    ) -> None: ...


class TemporalMailSyncStarter:
    """Signal-with-start: the mailbox's `MailboxSync` gets the `changed` signal, and is
    started first if none is running. Many pushes in a row → one running sync that loops
    once more (the signal is a hint, the cursor decides what is new)."""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def changed(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID, history_id: str
    ) -> None:
        await self._client.start_workflow(
            MailboxSync.run,
            MailSyncRef(str(tenant_id), str(connection_id)),
            id=mailsync_workflow_id(str(tenant_id), str(connection_id)),
            task_queue=WF_QUEUE,
            start_signal="changed",
            start_signal_args=[history_id],
        )


class LoggedMailSyncStarter:
    """`WORKFLOWS_BACKEND=inline` (tests, `make up-lite`): no Temporal to start anything on.
    The receipt is stored; `make mail-sync` (with the workers up) fetches what arrived."""

    async def changed(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID, history_id: str
    ) -> None:
        log.info(
            "mailbox changed; no workflow backend to sync it",
            extra={"connection_id": str(connection_id), "history_id": history_id},
        )


# ------------------------------------------------------------------ an uploaded document (P2-11)


class DocumentIndexer(Protocol):
    """Index one stored, queued upload. Returns the workflow id (temporal) or None."""

    async def start(self, tenant_id: uuid.UUID, upload_id: uuid.UUID) -> str | None: ...


class TemporalDocumentIndexer:
    """Start `DocumentIndex` and return at once: the web app polls the list (the API's
    deadline is 30 s; a long policy takes longer than that)."""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def start(self, tenant_id: uuid.UUID, upload_id: uuid.UUID) -> str | None:
        workflow_id = document_workflow_id(str(tenant_id), str(upload_id))
        await self._client.start_workflow(
            DocumentIndex.run,
            DocumentUploadRef(str(tenant_id), str(upload_id)),
            id=workflow_id,
            task_queue=WF_QUEUE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
        return workflow_id


class InlineDocumentIndexer:
    """`WORKFLOWS_BACKEND=inline`: the same activity code, inside the request. An outage the
    workflow would retry marks the upload failed here (nothing would retry it)."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        gateway: LlmGateway,
        store: ObjectStore,
    ) -> None:
        self._sessions, self._gateway, self._store = sessionmaker, gateway, store

    async def start(self, tenant_id: uuid.UUID, upload_id: uuid.UUID) -> str | None:
        try:
            await uploads.index_upload(
                self._sessions, self._gateway, self._store, tenant_id, upload_id
            )
        except Exception:
            log.warning("inline document indexing failed", exc_info=True)
            await uploads.mark_failed(
                self._sessions, self._store, tenant_id, upload_id, uploads.REASON_UNAVAILABLE
            )
        return None
