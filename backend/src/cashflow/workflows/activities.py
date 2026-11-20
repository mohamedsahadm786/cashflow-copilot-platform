"""The `io` activities: every step that reads or writes Postgres, S3, the bank drop or the ERP.

Each one is **safe to run twice** (Temporal retries an activity whose worker died before it
reported back, so a step can run again after its work was already committed):
- `match_statement` matches only lines still `new` (1.8), then reads the statement's state
  back from the database, so a second run reports exactly what the first one did;
- `match_line` leaves a line that isn't `new` alone;
- `line_state` only reads;
- `remind_review` writes its audit row once per reminder number;
- `store_bank_file` loads a file (SHA-256 dedupe) and only then moves it out of the drop, so
  a crash in between means the next poll loads it again as a no-op;
- `erp_sync` resumes from the cursor committed with the last batch.

The tenant comes from the workflow input (never from a bank file or a model) and every query
runs inside `tenant_transaction`, so RLS applies here exactly as it does in the API.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.audit import log as audit
from cashflow.bankfiles import BankFileError
from cashflow.bankfiles.ingest import MAX_FILE_BYTES, ingest_bank_file
from cashflow.connectors.bank.folder import FolderBankSource, RemoteFile
from cashflow.db.enums import ActorType, BankLineStatus, Direction
from cashflow.db.models.cash import BankLine, BankStatement
from cashflow.db.models.ledger import AuditLog
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.types import LlmError, ProviderError, ProviderUnavailable
from cashflow.matching.service import (
    ai_match_line,
    match_bank_line,
    match_new_lines,
    rematch_unmatched,
)
from cashflow.security.envelope import Kms
from cashflow.storage.objects import ObjectStore
from cashflow.sync.connections import open_erp_connector
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.types import (
    ErpSyncRef,
    ErpSyncSummary,
    FileRef,
    LineRef,
    LineState,
    MatchSummary,
    PollRef,
    Reminder,
    StatementRef,
    StoredFile,
    TenantRef,
)

FINAL = frozenset({BankLineStatus.APPLIED, BankLineStatus.AUTO_APPLIED, BankLineStatus.IGNORED})
REMINDER_ACTION = "bank_line.review_reminder"


def _not_found(what: str) -> ApplicationError:
    # A missing row won't appear on a retry: fail at once (BLUEPRINT 9.2 non-retryable).
    return ApplicationError(f"{what} not found", type="ValidationError", non_retryable=True)


def _state(status: BankLineStatus) -> LineState:
    return LineState(status.value, status in FINAL)


class BankActivities:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessionmaker

    @activity.defn(name="match_statement")
    async def match_statement(self, ref: StatementRef) -> MatchSummary:
        """The rules (R1-R6) over the statement's new credit lines, one transaction each."""
        tenant_id, statement_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.statement_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            if await s.get(BankStatement, statement_id) is None:
                raise _not_found("bank statement")
        await match_new_lines(self._sessions, tenant_id, statement_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            rows = (
                await s.execute(
                    select(BankLine.id, BankLine.status)
                    .where(
                        BankLine.statement_id == statement_id,
                        BankLine.direction == Direction.CREDIT,
                    )
                    .order_by(BankLine.value_date, BankLine.line_no)
                )
            ).all()
        count = {status: sum(r.status is status for r in rows) for status in BankLineStatus}
        return MatchSummary(
            auto_applied=count[BankLineStatus.AUTO_APPLIED],
            review=count[BankLineStatus.REVIEW],
            unmatched=count[BankLineStatus.UNMATCHED],
            # Everything not finished needs a person (or, a `new` line whose invoice changed
            # under the rules, another try): one CashApplication each.
            follow_up=[str(r.id) for r in rows if r.status not in FINAL],
        )

    @activity.defn(name="line_state")
    async def line_state(self, ref: LineRef) -> LineState:
        async with tenant_transaction(self._sessions, uuid.UUID(ref.tenant_id)) as s:
            status = await s.scalar(
                select(BankLine.status).where(BankLine.id == uuid.UUID(ref.bank_line_id))
            )
        if status is None:
            raise _not_found("bank line")
        return _state(status)

    @activity.defn(name="match_line")
    async def match_line(self, ref: LineRef) -> LineState:
        """The rules for one line still `new` (a line already decided is left alone)."""
        async with tenant_transaction(self._sessions, uuid.UUID(ref.tenant_id)) as s:
            outcome = await match_bank_line(
                s, uuid.UUID(ref.tenant_id), uuid.UUID(ref.bank_line_id)
            )
        return _state(outcome.status)

    @activity.defn(name="remind_review")
    async def remind_review(self, reminder: Reminder) -> bool:
        """One audit row per reminder (the review queue shows the oldest first). Returns
        False when there was nothing to do: already reminded, or the line is finished."""
        tenant_id = uuid.UUID(reminder.line.tenant_id)
        line_id = uuid.UUID(reminder.line.bank_line_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            status = await s.scalar(
                select(BankLine.status).where(BankLine.id == line_id).with_for_update()
            )
            if status is None:
                raise _not_found("bank line")
            if status in FINAL:
                return False
            done = await s.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.subject_id == line_id,
                    AuditLog.action == REMINDER_ACTION,
                    AuditLog.details["reminder"].as_integer() == reminder.number,
                )
            )
            if done:
                return False
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action=REMINDER_ACTION,
                subject_type="bank_line",
                subject_id=line_id,
                details={"reminder": reminder.number, "status": status.value},
            )
        return True

    @activity.defn(name="rematch_unmatched")
    async def rematch_unmatched(self, ref: TenantRef) -> int:
        """The rules again over the tenant's unmatched lines; how many got a proposal."""
        return len(await rematch_unmatched(self._sessions, uuid.UUID(ref.tenant_id)))

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.match_statement,
            self.line_state,
            self.match_line,
            self.remind_review,
            self.rematch_unmatched,
        ]


POLL_LIMIT = 100  # files per poll run; more wait for the next run (keeps the history small)


class PollActivities:
    """The bank drop: a folder per tenant on the laptop (`var/bank_drop/{slug}/`), SFTP in M6."""

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], store: ObjectStore, root: Path
    ) -> None:
        self._sessions, self._store, self._root = sessionmaker, store, root

    @activity.defn(name="list_bank_files")
    async def list_bank_files(self, ref: PollRef) -> list[FileRef]:
        files = await FolderBankSource(self._root, ref.tenant_slug).list_files()
        return [FileRef(ref.tenant_id, ref.tenant_slug, f.name, f.size) for f in files][:POLL_LIMIT]

    @activity.defn(name="store_bank_file")
    async def store_bank_file(self, ref: FileRef) -> StoredFile:
        """Read the file **here** (the bytes never enter Temporal's history), load it (S3 +
        rows, 1.7), then move it to `processed/`; a file that can't be read → `rejected/`."""
        source = FolderBankSource(self._root, ref.tenant_slug)
        f = RemoteFile(ref.name, ref.size)
        if ref.size > MAX_FILE_BYTES:
            await source.finish(f, "rejected")
            return StoredFile(ref.name, "rejected", error="the file is larger than 10 MB")
        try:
            loaded = await ingest_bank_file(
                self._sessions,
                self._store,
                tenant_id=uuid.UUID(ref.tenant_id),
                file_name=ref.name,
                data=await source.download(f),
                actor_type=ActorType.SYSTEM,
                actor_id=None,
            )
        except BankFileError as exc:
            await source.finish(f, "rejected")
            return StoredFile(ref.name, "rejected", error=str(exc))
        await source.finish(f, "processed")
        return StoredFile(
            ref.name,
            "loaded" if loaded.created else "duplicate",
            str(loaded.statement_id),
            loaded.sha256,
        )

    def all(self) -> list[Callable[..., Any]]:
        return [self.list_bank_files, self.store_bank_file]


class ErpActivities:
    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], kms: Kms, *, allow_fake: bool
    ) -> None:
        self._sessions, self._kms, self._allow_fake = sessionmaker, kms, allow_fake

    @activity.defn(name="erp_sync")
    async def erp_sync(self, ref: ErpSyncRef) -> ErpSyncSummary:
        """One incremental sync (1.6b). Each batch of 50 commits with its cursor and sends a
        heartbeat; a retry after a crash resumes from the last committed batch. A wrong
        password or bad ERP data (`PermanentConnectorError`, `SyncError`) is not retried."""
        tenant_id, connection_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.connection_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            connector = await open_erp_connector(
                s, self._kms, connection_id, allow_fake=self._allow_fake
            )
        try:
            report = await run_erp_sync(
                self._sessions, tenant_id, connection_id, connector, on_batch=activity.heartbeat
            )
        finally:
            await connector.aclose()
        return ErpSyncSummary(
            report.customers_created,
            report.customers_updated,
            report.invoices_created,
            report.invoices_updated,
            report.events,
        )

    def all(self) -> list[Callable[..., Any]]:
        return [self.erp_sync]


class AiActivities:
    """The `llm` queue (the `worker-agents` process): the AI step for unmatched lines."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], gateway: LlmGateway) -> None:
        self._sessions, self._gateway = sessionmaker, gateway

    @activity.defn(name="ai_suggest")
    async def ai_suggest(self, ref: LineRef) -> LineState:
        """Ask the model about one unmatched line; a usable answer becomes a proposal for a
        person. A refusal of the gateway (budget spent, an answer that never fits the
        schema) is no reason to retry: the line simply stays for a person. An outage
        (`ProviderUnavailable`) is raised, so Temporal retries it."""
        tenant_id, line_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.bank_line_id)
        try:
            outcome = await ai_match_line(
                self._sessions, self._gateway, tenant_id, line_id, activity.info().workflow_id
            )
        except LlmError as exc:
            if isinstance(exc, ProviderUnavailable) or (
                isinstance(exc, ProviderError) and exc.retryable
            ):
                raise
            activity.logger.warning("AI step skipped", extra={"why": type(exc).__name__})
            async with tenant_transaction(self._sessions, tenant_id) as s:
                status = await s.scalar(select(BankLine.status).where(BankLine.id == line_id))
            if status is None:
                raise _not_found("bank line") from exc
            return _state(status)
        return _state(outcome.status)

    def all(self) -> list[Callable[..., Any]]:
        return [self.ai_suggest]
