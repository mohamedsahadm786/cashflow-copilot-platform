"""The scheduled workflows (BankStatementPoll, ErpSync) on the time-skipping server with fake
activities, and the schedules' values (BLUEPRINT 9.3, agreed 19 Nov 2026)."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from temporalio import activity, workflow
from temporalio.client import ScheduleOverlapPolicy, WorkflowExecutionStatus
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.workflows import policies as p
from cashflow.workflows.bank import BankStatementIngest, CashApplication, statement_workflow_id
from cashflow.workflows.intake import BankStatementPoll, ErpSync
from cashflow.workflows.mail import email_recheck_workflow_id
from cashflow.workflows.schedules import bank_poll_schedule, erp_sync_schedule
from cashflow.workflows.types import (
    EmailRef,
    ErpSyncRef,
    ErpSyncSummary,
    FetchedEmail,
    FileRef,
    PollRef,
    StoredFile,
    TenantRef,
)
from tests.unit.test_workflows_bank import TENANT, FakeBank

HISTORIES = Path(__file__).resolve().parents[1] / "fixtures" / "workflow_histories"


class FakeIntake:
    """`list_bank_files`, `store_bank_file`, `erp_sync` by their real names."""

    def __init__(self, changed: int = 100) -> None:
        self.files = {"a.mt940": "loaded", "b.mt940": "duplicate", "c.csv": "rejected"}
        self.stored: list[str] = []
        self.syncs = 0
        self.changed = changed
        self.rematches = 0
        self.rechecks = 0
        self.held: list[EmailRef] = []  # P2-18: what `recheck_held_senders` releases
        self.ingested: list[EmailRef] = []  # what the fake EmailIngest runs were started with

    @activity.defn(name="list_bank_files")
    async def list_bank_files(self, ref: PollRef) -> list[FileRef]:
        return [FileRef(ref.tenant_id, ref.tenant_slug, n, 10) for n in sorted(self.files)]

    @activity.defn(name="store_bank_file")
    async def store_bank_file(self, ref: FileRef) -> StoredFile:
        self.stored.append(ref.name)
        outcome = self.files[ref.name]
        if outcome == "rejected":
            return StoredFile(ref.name, outcome, error="line 3: not a bank file")
        return StoredFile(ref.name, outcome, str(uuid.uuid4()), f"sha-{ref.name}")

    @activity.defn(name="erp_sync")
    async def erp_sync(self, ref: ErpSyncRef) -> ErpSyncSummary:
        self.syncs += 1
        return ErpSyncSummary(10, 0, self.changed, 0, 10 + self.changed)

    @activity.defn(name="rematch_unmatched")
    async def rematch_unmatched(self, ref: TenantRef) -> int:
        self.rematches += 1
        return 1

    @activity.defn(name="recheck_held_senders")
    async def recheck_held_senders(self, ref: TenantRef) -> list[EmailRef]:
        self.rechecks += 1
        return list(self.held)

    @activity.defn(name="fake_email_ingested")
    async def fake_email_ingested(self, ref: EmailRef) -> None:
        self.ingested.append(ref)

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.list_bank_files,
            self.store_bank_file,
            self.erp_sync,
            self.rematch_unmatched,
            self.recheck_held_senders,
            self.fake_email_ingested,
        ]


@workflow.defn(name="EmailIngest", sandboxed=False)
class FakeEmailIngest:
    """The real one's name: what `ErpSync` starts for a released email (P2-18). It reports
    each run through an activity, as a real workflow would. Not sandboxed: this test module
    reads files at import (the sandbox refuses that)."""

    @workflow.run
    async def run(self, ref: EmailRef) -> FetchedEmail:
        await workflow.execute_activity(
            "fake_email_ingested",
            ref,
            task_queue=p.IO_QUEUE,
            start_to_close_timeout=timedelta(seconds=10),
        )
        return FetchedEmail(f"id-{ref.message_id}", "duplicate")


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


@asynccontextmanager
async def workers(env: WorkflowEnvironment, intake: FakeIntake) -> AsyncIterator[None]:
    bank = FakeBank({}, follow_up=[])
    # FakeBank also has rematch_unmatched: register only the intake's one.
    bank_acts = [a for a in bank.all() if a.__name__ != "rematch_unmatched"]
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.WF_QUEUE,
                workflows=[
                    BankStatementPoll,
                    ErpSync,
                    BankStatementIngest,
                    CashApplication,
                    FakeEmailIngest,
                ],
            )
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.IO_QUEUE, activities=[*intake.all(), *bank_acts])
        )
        yield


async def test_the_poll_loads_every_file_and_ingests_only_the_new_ones(
    env: WorkflowEnvironment,
) -> None:
    intake = FakeIntake()
    async with workers(env, intake):
        handle = await env.client.start_workflow(
            BankStatementPoll.run,
            PollRef(TENANT, "rimalcrest"),
            id=f"{TENANT}:bank-poll-test",
            task_queue=p.WF_QUEUE,
        )
        stored = await handle.result()
        assert [(s.name, s.outcome) for s in stored] == [
            ("a.mt940", "loaded"),
            ("b.mt940", "duplicate"),
            ("c.csv", "rejected"),
        ]
        assert intake.stored == ["a.mt940", "b.mt940", "c.csv"]
        child = env.client.get_workflow_handle(statement_workflow_id(TENANT, "sha-a.mt940"))
        assert (await child.describe()).status in {
            WorkflowExecutionStatus.RUNNING,
            WorkflowExecutionStatus.COMPLETED,
        }
        for name in ("b.mt940", "c.csv"):  # nothing starts for a duplicate or a rejected file
            with pytest.raises(Exception, match="not found"):
                await env.client.get_workflow_handle(
                    statement_workflow_id(TENANT, f"sha-{name}")
                ).describe()
        if os.environ.get("CASHFLOW_RECORD_HISTORIES") == "1":  # refresh the replay fixture
            (HISTORIES / "bank_statement_poll_v1.json").write_text(
                (await handle.fetch_history()).to_json(), encoding="utf-8"
            )


async def test_erp_sync_runs_one_sync_and_returns_its_summary(env: WorkflowEnvironment) -> None:
    intake = FakeIntake()
    async with workers(env, intake):
        summary = await env.client.execute_workflow(
            ErpSync.run,
            ErpSyncRef(TENANT, str(uuid.uuid4())),
            id=f"{TENANT}:erp-sync-test",
            task_queue=p.WF_QUEUE,
        )
    assert summary == ErpSyncSummary(10, 0, 100, 0, 110)
    assert intake.syncs == 1
    assert intake.rematches == 1  # new invoices: unmatched payments get the rules again


async def test_a_sync_that_changed_no_invoice_rematches_nothing(env: WorkflowEnvironment) -> None:
    intake = FakeIntake(changed=0)
    async with workers(env, intake):
        await env.client.execute_workflow(
            ErpSync.run,
            ErpSyncRef(TENANT, str(uuid.uuid4())),
            id=f"{TENANT}:erp-sync-quiet",
            task_queue=p.WF_QUEUE,
        )
    assert intake.rematches == 0
    assert intake.rechecks == 1  # P2-18: the held emails are looked at after every sync


async def test_erp_sync_reruns_each_released_email_once(env: WorkflowEnvironment) -> None:
    """P2-18: each email `recheck_held_senders` releases gets one `EmailIngest` with the
    recheck id; a second sync that returns the same email (released, not re-run yet in its
    eyes) starts nothing new: the finished run's id refuses it."""
    intake = FakeIntake(changed=0)
    connection = str(uuid.uuid4())
    intake.held = [EmailRef(TENANT, connection, "m0001"), EmailRef(TENANT, connection, "m0002")]
    async with workers(env, intake):
        for run in ("a", "b"):
            await env.client.execute_workflow(
                ErpSync.run,
                ErpSyncRef(TENANT, connection),
                id=f"{TENANT}:erp-sync-recheck-{run}",
                task_queue=p.WF_QUEUE,
            )
            for m in ("m0001", "m0002"):  # wait for the abandoned children
                await env.client.get_workflow_handle(
                    email_recheck_workflow_id(TENANT, connection, m)
                ).result()
    assert intake.rechecks == 2
    assert intake.ingested == intake.held  # once each, across both syncs
    assert email_recheck_workflow_id(TENANT, connection, "m0001") == (
        f"{TENANT}:email:{connection}:m0001:recheck"
    )


async def test_erp_sync_with_nothing_held_starts_nothing(env: WorkflowEnvironment) -> None:
    intake = FakeIntake(changed=0)
    async with workers(env, intake):
        await env.client.execute_workflow(
            ErpSync.run,
            ErpSyncRef(TENANT, str(uuid.uuid4())),
            id=f"{TENANT}:erp-sync-nothing-held",
            task_queue=p.WF_QUEUE,
        )
    assert (intake.rechecks, intake.ingested) == (1, [])


# ------------------------------------------------------------------ the schedules' values


def test_the_bank_poll_schedule() -> None:
    tenant = uuid.UUID(TENANT)
    schedule_id, schedule = bank_poll_schedule(tenant, "rimalcrest")
    assert schedule_id == f"{TENANT}:sched:bank-poll"
    assert [i.every for i in schedule.spec.intervals] == [timedelta(minutes=10)]
    assert schedule.spec.jitter == timedelta(seconds=60)
    assert schedule.policy.overlap is ScheduleOverlapPolicy.SKIP
    assert schedule.policy.catchup_window == timedelta(minutes=10)  # not Temporal's 1 year
    assert schedule.action.id == f"{TENANT}:bank-poll"  # type: ignore[attr-defined]
    assert schedule.action.args == [PollRef(TENANT, "rimalcrest")]  # type: ignore[attr-defined]


def test_the_erp_sync_schedule() -> None:
    tenant, connection = uuid.UUID(TENANT), uuid.uuid4()
    schedule_id, schedule = erp_sync_schedule(tenant, connection)
    assert schedule_id == f"{TENANT}:sched:erp-sync:{connection}"
    assert [i.every for i in schedule.spec.intervals] == [timedelta(minutes=15)]
    assert schedule.spec.jitter == timedelta(seconds=60)
    assert schedule.policy.overlap is ScheduleOverlapPolicy.SKIP
    assert schedule.policy.catchup_window == timedelta(minutes=10)
