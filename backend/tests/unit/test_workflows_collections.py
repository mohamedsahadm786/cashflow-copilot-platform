"""CollectionCase and CollectionsScan (phase 4.1) on the time-skipping server with fake
activities: the loop does what `collection_evaluate` says (draft on the llm queue, wait for
a person, send on the io queue, a durable timer until the next step's date, end when done);
a signal cuts a wait short and a repeated event id is ignored; nothing is sent before an
approval; a long case continues as new; the scan starts one case per invoice and leaves a
running one alone."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.workflows import policies as p
from cashflow.workflows.collections import (
    CollectionCase,
    CollectionsScan,
    collection_workflow_id,
)
from cashflow.workflows.types import (
    CaseChanged,
    CollectionDecision,
    CollectionRef,
    CollectionStepDone,
    CollectionStepRef,
    ScanSummary,
    TenantRef,
)
from tests.unit.test_workflows_bank import TENANT

INVOICE = "0193a000-0000-7000-8000-0000000c0076"
REF = CollectionRef(TENANT, INVOICE)


class World:
    """The case as the fake activities see it: a script of decisions, then `done`."""

    def __init__(self, script: list[CollectionDecision]) -> None:
        self.script = list(script)
        self.log: list[str] = []
        self.scan: list[str] = []

    @activity.defn(name="collection_evaluate")
    async def collection_evaluate(self, ref: CollectionStepRef) -> CollectionDecision:
        d = self.script.pop(0) if self.script else CollectionDecision("done", reason="paid")
        self.log.append(f"evaluate:{d.kind}")
        return d

    @activity.defn(name="collection_draft")
    async def collection_draft(self, ref: CollectionStepRef) -> CollectionStepDone:
        self.log.append(f"draft:{ref.step}")
        return CollectionStepDone("drafted", "om-1")

    @activity.defn(name="collection_send")
    async def collection_send(self, ref: CollectionStepRef) -> CollectionStepDone:
        self.log.append(f"send:{ref.message_id}")
        return CollectionStepDone("sent", ref.message_id)

    @activity.defn(name="collection_scan")
    async def collection_scan(self, ref: TenantRef) -> list[str]:
        return self.scan

    def io(self) -> list[Callable[..., Any]]:
        return [self.collection_evaluate, self.collection_send, self.collection_scan]


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as e:
        yield e


@asynccontextmanager
async def workers(env: WorkflowEnvironment, world: World) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.WF_QUEUE, workflows=[CollectionCase, CollectionsScan])
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.IO_QUEUE, activities=world.io())
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.LLM_QUEUE, activities=[world.collection_draft])
        )
        yield


async def _until(handle: WorkflowHandle[Any, Any], status: str) -> None:
    for _ in range(200):
        with contextlib.suppress(Exception):
            if await handle.query("status") == status:
                return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {status}")


async def _start(env: WorkflowEnvironment) -> WorkflowHandle[Any, str]:
    return await env.client.start_workflow(
        CollectionCase.run, REF, id=collection_workflow_id(TENANT, INVOICE), task_queue=p.WF_QUEUE
    )


async def test_draft_then_wait_for_a_person_then_send_last(env: WorkflowEnvironment) -> None:
    world = World(
        [
            CollectionDecision("draft", step=3),
            CollectionDecision("await_decision", 3, message_id="om-1"),
            CollectionDecision("send", message_id="om-1", step=3),
            CollectionDecision("wait", wait_days=15, step=4),
        ]
    )
    async with workers(env, world):
        handle = await _start(env)
        await _until(handle, "await_decision")
        assert not any(x.startswith("send") for x in world.log)  # nothing sent before approval
        await handle.signal(CollectionCase.approval, CaseChanged("ev-1"))
        await handle.signal(CollectionCase.approval, CaseChanged("ev-1"))  # a repeat
        await _until(handle, "wait")
        await env.sleep(timedelta(days=15, minutes=1))  # the durable timer to the next date
        assert await handle.result() == "paid"
    assert world.log == [
        "evaluate:draft",
        "draft:3",
        "evaluate:await_decision",
        "evaluate:send",
        "send:om-1",
        "evaluate:wait",
        "evaluate:done",
    ]


async def test_a_signal_cuts_a_long_pause_short(env: WorkflowEnvironment) -> None:
    world = World([CollectionDecision("wait", wait_days=7, reason="dispute")])
    async with workers(env, world):
        handle = await _start(env)
        await _until(handle, "wait:dispute")
        await handle.signal(CollectionCase.dispute_changed, CaseChanged("ev-9"))
        assert await handle.result() == "paid"
    assert world.log == ["evaluate:wait", "evaluate:done"]


async def test_a_long_case_continues_as_new(env: WorkflowEnvironment) -> None:
    turns = p.COLLECTION_TURNS + 3
    world = World([CollectionDecision("wait", wait_days=1) for _ in range(turns)])
    async with workers(env, world):
        handle = await _start(env)
        await env.sleep(timedelta(days=turns + 1))
        assert await handle.result() == "paid"
        history = await handle.fetch_history()
    # The final run's history holds only its own turns: the earlier ones continued as new.
    evaluated = sum(
        1 for e in history.events if e.HasField("activity_task_scheduled_event_attributes")
    )
    assert evaluated <= 4
    assert world.log.count("evaluate:wait") == turns


async def test_the_scan_starts_one_case_per_invoice(env: WorkflowEnvironment) -> None:
    world = World([CollectionDecision("wait", wait_days=30)])
    world.scan = [INVOICE]
    async with workers(env, world):
        first = await env.client.execute_workflow(
            CollectionsScan.run, TenantRef(TENANT), id="scan-1", task_queue=p.WF_QUEUE
        )
        handle = env.client.get_workflow_handle(collection_workflow_id(TENANT, INVOICE))
        await _until(handle, "wait")
        again = await env.client.execute_workflow(
            CollectionsScan.run, TenantRef(TENANT), id="scan-2", task_queue=p.WF_QUEUE
        )
    assert first == ScanSummary(1, 1)
    assert again == ScanSummary(1, 0)  # the running case is left alone
