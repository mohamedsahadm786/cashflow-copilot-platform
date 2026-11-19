"""The `io` activities of the bank flow: every step that reads or writes Postgres.

Each one is **safe to run twice** (Temporal retries an activity whose worker died before it
reported back, so a step can run again after its work was already committed):
- `match_statement` matches only lines still `new` (1.8), then reads the statement's state
  back from the database, so a second run reports exactly what the first one did;
- `match_line` leaves a line that isn't `new` alone;
- `line_state` only reads;
- `remind_review` writes its audit row once per reminder number.

The tenant comes from the workflow input (never from a bank file or a model) and every query
runs inside `tenant_transaction`, so RLS applies here exactly as it does in the API.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.audit import log as audit
from cashflow.db.enums import ActorType, BankLineStatus, Direction
from cashflow.db.models.cash import BankLine, BankStatement
from cashflow.db.models.ledger import AuditLog
from cashflow.matching.service import match_bank_line, match_new_lines
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.types import LineRef, LineState, MatchSummary, Reminder, StatementRef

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

    def all(self) -> list[Callable[..., Any]]:
        return [self.match_statement, self.line_state, self.match_line, self.remind_review]
