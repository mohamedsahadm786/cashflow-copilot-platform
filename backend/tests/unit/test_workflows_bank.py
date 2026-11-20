"""The bank workflows on Temporal's time-skipping test server, with fake activities.

No Docker: `WorkflowEnvironment.start_time_skipping()` runs Temporal's test server (downloaded
once, then cached) and jumps over timers, so "3 days without a decision" takes milliseconds.
The activities are fakes with the real names, holding the lines' statuses in a dict; the
real activities against Postgres are in tests/integration/test_workflows_live.py.

The phase's proof at unit level: a CashApplication keeps its place while **no worker is
running at all**, receives the approval signal meanwhile, and a brand-new worker finishes it
from the history (`test_a_new_worker_finishes_what_a_stopped_one_started`).
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowExecutionStatus, WorkflowHandle, WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from cashflow.bankfiles.ingest import IngestResult
from cashflow.db.enums import BankFileFormat
from cashflow.workflows import policies as p
from cashflow.workflows.bank import (
    BankStatementIngest,
    CashApplication,
    line_workflow_id,
    statement_workflow_id,
)
from cashflow.workflows.intake import BankStatementPoll, ErpSync
from cashflow.workflows.runner import TemporalMatcher
from cashflow.workflows.types import (
    LineChanged,
    LineRef,
    LineState,
    MatchSummary,
    Reminder,
    StatementRef,
    TenantRef,
)

TENANT = "7d3c0c7e-0000-4000-8000-000000000001"
HISTORIES = Path(__file__).resolve().parents[1] / "fixtures" / "workflow_histories"
FINAL = {"applied", "auto_applied", "ignored"}


class FakeBank:
    """The four `io` activities, by their real names, over an in-memory dict of statuses."""

    def __init__(self, statuses: dict[str, str], follow_up: list[str] | None = None) -> None:
        self.statuses, self.follow_up = statuses, follow_up or []
        self.calls: list[str] = []
        self.reminders: list[int] = []

    @activity.defn(name="match_statement")
    async def match_statement(self, ref: StatementRef) -> MatchSummary:
        self.calls.append("match_statement")
        return MatchSummary(auto_applied=2, review=1, unmatched=0, follow_up=self.follow_up)

    @activity.defn(name="line_state")
    async def line_state(self, ref: LineRef) -> LineState:
        self.calls.append(f"line_state:{ref.bank_line_id}")
        status = self.statuses[ref.bank_line_id]
        return LineState(status, status in FINAL)

    @activity.defn(name="match_line")
    async def match_line(self, ref: LineRef) -> LineState:
        self.calls.append(f"match_line:{ref.bank_line_id}")
        self.statuses[ref.bank_line_id] = "review"
        return LineState("review", False)

    @activity.defn(name="remind_review")
    async def remind_review(self, reminder: Reminder) -> bool:
        self.reminders.append(reminder.number)
        return True

    @activity.defn(name="rematch_unmatched")
    async def rematch_unmatched(self, ref: TenantRef) -> int:
        return 0

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.match_statement,
            self.line_state,
            self.match_line,
            self.remind_review,
            self.rematch_unmatched,
        ]


class FakeAi:
    """The `llm` queue's `ai_suggest`: turns an unmatched line into `review` (a proposal for
    a person), or fails like an outage that outlasts the retries."""

    def __init__(self, bank: FakeBank, fail: bool = False) -> None:
        self.bank, self.fail, self.calls = bank, fail, 0

    @activity.defn(name="ai_suggest")
    async def ai_suggest(self, ref: LineRef) -> LineState:
        self.calls += 1
        if self.fail:
            raise ApplicationError("provider unavailable", non_retryable=True)
        self.bank.statuses[ref.bank_line_id] = "review"
        return LineState("review", False)


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


@asynccontextmanager
async def workers(
    env: WorkflowEnvironment, fake: FakeBank, *, cache: bool = True, ai: FakeAi | None = None
) -> AsyncIterator[None]:
    """The two queues of `make worker`: `wf` (workflow code) and `io` (the fakes).
    `cache=False`: the worker keeps no workflow in memory, so every step is rebuilt from the
    history (and nothing is pinned to this worker's sticky queue when it stops)."""
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.WF_QUEUE,
                workflows=[BankStatementIngest, CashApplication],
                max_cached_workflows=100 if cache else 0,
            )
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.IO_QUEUE, activities=fake.all())
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.LLM_QUEUE, activities=[(ai or FakeAi(fake)).ai_suggest])
        )
        yield


async def until(check: Callable[[], bool | Awaitable[bool]], seconds: float = 10) -> None:
    """Poll (real time) until `check` is true: activities run on the worker's own tasks."""
    async with asyncio.timeout(seconds):
        while True:
            ok = check()
            if ok if isinstance(ok, bool) else await ok:
                return
            await asyncio.sleep(0.05)


async def start_line(env: WorkflowEnvironment, line_id: str) -> WorkflowHandle[Any, str]:
    return await env.client.start_workflow(
        CashApplication.run,
        LineRef(TENANT, line_id),
        id=line_workflow_id(TENANT, line_id),
        task_queue=p.WF_QUEUE,
    )


async def waiting(handle: WorkflowHandle[Any, str], status: str = "review") -> None:
    async def check() -> bool:
        return await handle.query(CashApplication.status) == status

    await until(check)


# ------------------------------------------------------------------ BankStatementIngest


async def test_ingest_runs_the_rules_once_and_starts_one_child_per_open_line(
    env: WorkflowEnvironment,
) -> None:
    open_lines = [f"L{i}" for i in range(45)]  # 3 batches of CHILD_BATCH = 20
    fake = FakeBank(dict.fromkeys(open_lines, "review"), follow_up=open_lines)
    async with workers(env, fake):
        summary = await env.client.execute_workflow(
            BankStatementIngest.run,
            StatementRef(TENANT, str(uuid.uuid4())),
            id=statement_workflow_id(TENANT, "a3f9"),
            task_queue=p.WF_QUEUE,
        )
        assert summary == MatchSummary(2, 1, 0, open_lines)
        assert fake.calls.count("match_statement") == 1
        for line in (open_lines[0], open_lines[-1]):
            child = await env.client.get_workflow_handle(line_workflow_id(TENANT, line)).describe()
            # Abandoned on purpose: the line lives on after the file's workflow is done.
            assert child.status is WorkflowExecutionStatus.RUNNING


async def test_a_line_already_followed_is_not_started_twice(env: WorkflowEnvironment) -> None:
    fake = FakeBank({"L1": "review", "L2": "review"}, follow_up=["L1", "L2"])
    async with workers(env, fake):
        first = await start_line(env, "L1")  # e.g. a re-run of the same file after a crash
        await waiting(first)
        ingest = await env.client.start_workflow(
            BankStatementIngest.run,
            StatementRef(TENANT, str(uuid.uuid4())),
            id=statement_workflow_id(TENANT, "b7c1"),
            task_queue=p.WF_QUEUE,
        )
        await ingest.result()
        again = await env.client.get_workflow_handle(line_workflow_id(TENANT, "L1")).describe()
        assert again.run_id == first.result_run_id  # the same run, not a second one
        if os.environ.get("CASHFLOW_RECORD_HISTORIES") == "1":  # refresh the replay fixture
            history = await ingest.fetch_history()
            (HISTORIES / "bank_statement_ingest_v1.json").write_text(
                history.to_json(), encoding="utf-8"
            )


# ------------------------------------------------------------------ CashApplication


async def test_a_signal_makes_it_look_again_and_it_ends_once_the_line_is_applied(
    env: WorkflowEnvironment,
) -> None:
    fake = FakeBank({"L2": "review"})
    async with workers(env, fake):
        handle = await start_line(env, "L2")
        await waiting(handle)
        # A rejection: the line is still open, so it keeps waiting.
        fake.statuses["L2"] = "rejected"
        await handle.signal(CashApplication.line_changed, LineChanged("ev-1"))
        await waiting(handle, "rejected")
        # A manual match, approved: one transaction in the API applied the money (option A).
        fake.statuses["L2"] = "applied"
        await handle.signal(CashApplication.line_changed, LineChanged("ev-2"))
        assert await handle.result() == "applied"
    assert fake.calls == ["line_state:L2"] * 3
    assert fake.reminders == []


async def test_the_same_signal_twice_is_handled_once(env: WorkflowEnvironment) -> None:
    fake = FakeBank({"L2": "review"})
    async with workers(env, fake):
        handle = await start_line(env, "L2")
        await waiting(handle)
        await handle.signal(CashApplication.line_changed, LineChanged("ev-1"))
        await until(lambda: len(fake.calls) == 2)
        await handle.signal(CashApplication.line_changed, LineChanged("ev-1"))  # a re-send
        fake.statuses["L2"] = "applied"
        await handle.signal(CashApplication.line_changed, LineChanged("ev-2"))
        assert await handle.result() == "applied"
    assert fake.calls == ["line_state:L2"] * 3  # start, ev-1, ev-2: the repeat was ignored


async def test_a_line_left_new_gets_the_rules_again(env: WorkflowEnvironment) -> None:
    fake = FakeBank({"L3": "new"})  # its invoice changed while the file's rules ran
    async with workers(env, fake):
        handle = await start_line(env, "L3")
        await waiting(handle)
    assert fake.calls == ["line_state:L3", "match_line:L3"]


async def test_an_unmatched_line_gets_the_ai_step_once_on_the_llm_queue(
    env: WorkflowEnvironment,
) -> None:
    fake = FakeBank({"L6": "unmatched"})
    ai = FakeAi(fake)
    async with workers(env, fake, ai=ai):
        handle = await start_line(env, "L6")
        await waiting(handle)  # now "review": a proposal waits for a person
    assert ai.calls == 1


async def test_when_the_ai_step_fails_the_line_still_waits_for_a_person(
    env: WorkflowEnvironment,
) -> None:
    fake = FakeBank({"L7": "unmatched"})
    ai = FakeAi(fake, fail=True)
    async with workers(env, fake, ai=ai):
        handle = await start_line(env, "L7")
        await waiting(handle, "unmatched")
        fake.statuses["L7"] = "applied"  # a person matched it by hand
        await handle.signal(CashApplication.line_changed, LineChanged("ev-manual"))
        assert await handle.result() == "applied"
    assert ai.calls == 1


async def test_reminders_after_3_days_then_daily(env: WorkflowEnvironment) -> None:
    fake = FakeBank({"L4": "review"})
    async with workers(env, fake):
        handle = await start_line(env, "L4")
        await waiting(handle)
        await env.sleep(timedelta(days=2, hours=23))
        assert fake.reminders == []
        await env.sleep(timedelta(hours=2))  # 3 days 1 hour
        await until(lambda: fake.reminders == [1])
        await env.sleep(timedelta(days=1))
        await until(lambda: fake.reminders == [1, 2])
        fake.statuses["L4"] = "applied"
        await handle.signal(CashApplication.line_changed, LineChanged("ev-9"))
        assert await handle.result() == "applied"


async def test_a_new_worker_finishes_what_a_stopped_one_started(env: WorkflowEnvironment) -> None:
    """The durability proof: worker A starts the line and is stopped. With **no worker at
    all**, the approval happens and the signal is sent (the server keeps it). Worker B, a
    fresh process with an empty cache, rebuilds the workflow from its history and ends it."""
    statuses = {"L5": "review"}
    worker_a = FakeBank(statuses)
    async with workers(env, worker_a, cache=False):
        handle = await start_line(env, "L5")
        await waiting(handle)
    # No worker is running now.
    statuses["L5"] = "applied"  # Omar approved: approval + money in one transaction (API)
    await handle.signal(CashApplication.line_changed, LineChanged("ev-approved"))
    worker_b = FakeBank(statuses)
    async with workers(env, worker_b, cache=False):
        assert await handle.result() == "applied"
    assert worker_a.calls == ["line_state:L5"]
    assert worker_b.calls == ["line_state:L5"]  # B did NOT redo A's step: it was in history
    if os.environ.get("CASHFLOW_RECORD_HISTORIES") == "1":  # refresh the replay fixture
        history = await handle.fetch_history()
        (HISTORIES / "cash_application_v1.json").write_text(history.to_json(), encoding="utf-8")


async def test_the_saved_histories_still_replay() -> None:
    """Every change to workflow code must keep old running workflows on their path (BLUEPRINT
    9.4, versioning). A change that would take a different path fails here: then wrap it in
    `workflow.patched(...)` instead of editing the old path."""
    files = sorted(HISTORIES.glob("*.json"))
    assert files, "no saved workflow histories"
    replayer = Replayer(
        workflows=[BankStatementIngest, CashApplication, BankStatementPoll, ErpSync]
    )
    for f in files:
        history = WorkflowHistory.from_json(f.stem, f.read_text(encoding="utf-8"))
        await replayer.replay_workflow(history)


# ------------------------------------------------------------------ the upload API's runner


def loaded(sha: str) -> IngestResult:
    return IngestResult(uuid.uuid4(), True, BankFileFormat.MT940, 8, 5, "k", sha)


async def test_the_api_runner_returns_the_counts(env: WorkflowEnvironment) -> None:
    fake = FakeBank({"L1": "review"}, follow_up=["L1"])
    tenant = uuid.UUID(TENANT)
    async with workers(env, fake):
        matcher = TemporalMatcher(env.client)
        first = await matcher.match(tenant, loaded("c0ffee"))
        # Started again after it finished (a retried request): a new run, the same answer,
        # because the rules skip lines that aren't `new` and the summary is read back.
        second = await matcher.match(tenant, loaded("c0ffee"))
    assert (first.matching, first.auto_applied, first.review) == ("done", 2, 1)
    assert first == second
    assert first.workflow_id == f"{TENANT}:bank:c0ffee"


async def test_with_no_worker_it_answers_running_and_a_second_start_joins_the_first(
    env: WorkflowEnvironment,
) -> None:
    matcher = TemporalMatcher(env.client, wait_s=0.5)  # no worker at all
    counts = await matcher.match(uuid.UUID(TENANT), loaded("dead01"))
    assert counts.matching == "running"
    assert counts.workflow_id == f"{TENANT}:bank:dead01"
    handle = env.client.get_workflow_handle_for(BankStatementIngest.run, counts.workflow_id)
    run_id = (await handle.describe()).run_id
    await matcher.match(uuid.UUID(TENANT), loaded("dead01"))
    assert (await handle.describe()).run_id == run_id  # joined: still one run
    # The work isn't lost: the first worker to come up does it.
    fake = FakeBank({}, follow_up=[])
    async with workers(env, fake):
        assert (await handle.result()).auto_applied == 2
