"""The bank workflows with the **real** activities against Postgres (BUILD_GUIDE 2.3).

Temporal's time-skipping test server runs the workflows (no Docker for Temporal itself); the
activities are `BankActivities` over the test database, in the world of the matching tests:
the corpus ERP synced, all 13 bank files loaded, nothing matched yet.

What it proves:
- `BankStatementIngest` runs the rules over **its** file only and starts one CashApplication
  per line left for a person; its summary is what the database says;
- an approval (approve + apply in one transaction, as the API does: option A) followed by
  the signal ends that line's workflow with `applied`;
- a reminder lands in the audit log once, even if its activity runs twice, and never for
  a finished line.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import pytest
from sqlalchemy import text
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.workflows import policies as p
from cashflow.workflows.activities import REMINDER_ACTION, BankActivities
from cashflow.workflows.bank import (
    BankStatementIngest,
    CashApplication,
    line_workflow_id,
    statement_workflow_id,
)
from cashflow.workflows.types import LineChanged, LineRef, Reminder, StatementRef
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app
from tests.integration.test_cash_matching import TABLES, World, _build

pytestmark = pytest.mark.integration

FILE = "statement_2026-11-08.mt940"  # 5 credits: auto-applied, review and unmatched lines


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        w = await _build(app)
        yield w
        await drop_tenant(app, w.tenant_id, TABLES)


@asynccontextmanager
async def workers(env: WorkflowEnvironment, w: World) -> AsyncIterator[BankActivities]:
    activities = BankActivities(w.app.state.sessionmaker)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.WF_QUEUE,
                workflows=[BankStatementIngest, CashApplication],
            )
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.IO_QUEUE, activities=activities.all())
        )
        yield activities


async def statuses(w: World, file_name: str) -> dict[str, str]:
    async with w.tx() as s:
        rows = await s.execute(
            text(
                "SELECT l.id, l.status FROM bank_lines l JOIN bank_statements b"
                " ON b.id = l.statement_id WHERE b.file_name = :f AND l.direction = 'credit'"
            ),
            {"f": file_name},
        )
        return {str(r.id): r.status for r in rows}


async def first_row(w: World, sql: str, **params: object) -> Any:
    async with w.tx() as s:
        return (await s.execute(text(sql), params)).first()


async def test_ingest_approve_signal_and_remind_against_postgres(world: World) -> None:
    w, t = world, str(world.tenant_id)
    statement_id = await w.scalar("SELECT id FROM bank_statements WHERE file_name = :f", f=FILE)
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        workers(env, w) as activities,
    ):
        summary = await env.client.execute_workflow(
            BankStatementIngest.run,
            StatementRef(t, str(statement_id)),
            id=statement_workflow_id(t, "test-" + uuid.uuid4().hex),
            task_queue=p.WF_QUEUE,
        )

        # The summary is the database's view of this file, and only this file was matched.
        after = await statuses(w, FILE)
        assert summary.auto_applied == sum(v == "auto_applied" for v in after.values())
        assert summary.review == sum(v == "review" for v in after.values())
        assert summary.unmatched == sum(v == "unmatched" for v in after.values())
        assert summary.review >= 1 and summary.unmatched >= 1
        assert sorted(summary.follow_up) == sorted(
            k for k, v in after.items() if v in {"review", "unmatched"}
        )
        assert (
            await w.scalar(
                "SELECT count(*) FROM bank_lines l JOIN bank_statements b ON b.id = l.statement_id"
                " WHERE b.file_name <> :f AND l.status <> 'new' AND l.direction = 'credit'",
                f=FILE,
            )
            == 0
        )

        # A person approves one review line: approve + apply in one go (the API, option A).
        row = await first_row(
            w,
            "SELECT a.bank_line_id AS line, a.proposal_id AS proposal FROM payment_allocations a"
            " WHERE a.bank_line_id = ANY(:ids) AND a.status = 'pending_review'"
            " GROUP BY a.bank_line_id, a.proposal_id HAVING sum(a.amount) <= 250000 LIMIT 1",
            ids=[uuid.UUID(k) for k in summary.follow_up if after[k] == "review"],
        )
        review_line, proposal = str(row.line), row.proposal  # within the controller's limit
        await w.approve(proposal)
        await w.apply(proposal)
        handle = env.client.get_workflow_handle_for(
            CashApplication.run, line_workflow_id(t, review_line)
        )
        await handle.signal(CashApplication.line_changed, LineChanged("approval-1"))
        assert await handle.result() == "applied"

        # The reminder against Postgres: written once, even when the activity runs twice (a
        # retry). The 3-days-then-daily timer itself is tested in test_workflows_bank.py.
        waiting_line = next(k for k in summary.follow_up if after[k] == "unmatched")
        reminder = Reminder(LineRef(t, waiting_line), 1)
        assert await activities.remind_review(reminder) is True
        assert await activities.remind_review(reminder) is False
        assert (
            await w.scalar(
                "SELECT count(*) FROM audit_log WHERE subject_id = :l AND action = :a",
                l=uuid.UUID(waiting_line),
                a=REMINDER_ACTION,
            )
            == 1
        )
        # A finished line gets no reminder at all.
        assert await activities.remind_review(Reminder(LineRef(t, review_line), 1)) is False
