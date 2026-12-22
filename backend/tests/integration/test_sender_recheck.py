"""P2-18 against Postgres: an email the sender gate held is re-checked when the ERP sync adds
its sender (BUILD_LOG #076 step 9, live 22 Dec 2026).

The case: the damaged-goods dispute of the corpus (`fake-0023`, its classifier and extractor
answers are recorded) arrives before its sender is a contact; the gate holds it
(`needs_review` + an `unverified_sender` task). Then the ERP gets the contact and syncs:
- `ErpSync` (the real workflow and activities on the time-skipping server) releases it:
  the task closed with its resolution, one audit row, one `ar.email.sender_verified`, and
  `EmailIngest` runs again from the stored row (the same gate, then the recorded extractor)
  and opens the dispute, once; a second sync changes nothing;
- not released: an email older than 30 days, one a person already handled (its task
  closed), one whose sender only another tenant's ERP knows (RLS), one whose sender a
  person typed in by hand (no ERP fact);
- two syncs at once release it once.

The dispute agent is a stub here (it has its own recorded tests, 3.6): this file's subject
is the re-check, and a recording made for this tenant's exact exposure would add nothing.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from temporalio import activity
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.auth.approvals import seed_default_limits
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind
from cashflow.mail import sender
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows import policies as p
from cashflow.workflows.activities import BankActivities, ErpActivities
from cashflow.workflows.dispute_activities import DisputeActivities
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.intake import ErpSync
from cashflow.workflows.mail import DISPUTE_NAMESPACE, EmailIngest, email_recheck_workflow_id
from cashflow.workflows.types import (
    DisputeRecommended,
    DisputeRef,
    EmailToClassify,
    EmbeddedDispute,
    ErpSyncRef,
    TenantRef,
)
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app
from tests.integration.test_mailbox import TABLES, Setup, _classified, _tenant_with_mailbox

pytestmark = pytest.mark.integration

MESSAGE = "fake-0023"  # the damaged-goods dispute on INV-2026-0002 (recorded answers)


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Held:
    """A tenant with a mailbox, the corpus ERP behind an Odoo connection (`fake://corpus`),
    and `fake-0023` held by the gate because its sender's contact row is not there yet."""

    def __init__(self, st: Setup, erp_connection: uuid.UUID, email: EmailToClassify) -> None:
        self.st, self.erp_connection, self.email = st, erp_connection, email

    @property
    def tenant(self) -> str:
        return str(self.st.tenant_id)

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.st.app.state.sessionmaker, self.st.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def execute(self, sql: str, **params: object) -> None:
        async with tenant_transaction(self.st.app.state.sessionmaker, self.st.tenant_id) as s:
            await s.execute(text(sql), params)

    async def release(self) -> list[str]:
        out = await ActivityEnvironment().run(
            self.st.activities().recheck_held_senders, TenantRef(self.tenant)
        )
        return [r.message_id for r in out]

    async def sync_erp(self) -> None:
        """The ERP sync on its own (the contact comes back), without the workflow."""
        await run_erp_sync(
            self.st.app.state.sessionmaker,
            self.st.tenant_id,
            self.erp_connection,
            FakeErpConnector(),
        )

    async def state(self) -> tuple[str, str]:
        email = (
            await self.rows(
                "SELECT status FROM email_messages WHERE id = :i", i=self.email.email_id
            )
        )[0]
        task = (await self.rows("SELECT status FROM ar_tasks"))[0]
        return email.status, task.status


async def _hold(app: FastAPI) -> Held:
    st = await _tenant_with_mailbox(app)
    async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
        await seed_default_limits(s, st.tenant_id)
        erp = await create_connection(
            s,
            kms_from_settings(app.state.settings),
            tenant_id=st.tenant_id,
            kind=ConnectionKind.ODOO,
            display_name="ERP",
            config={"url": "fake://corpus", "database": "x"},
            secret="k",  # noqa: S106  (a test value; the fake ERP ignores it)
        )
    await run_erp_sync(app.state.sessionmaker, st.tenant_id, erp.id, FakeErpConnector())
    email = await _classified(st, MESSAGE)
    held = Held(st, erp.id, email)
    (row,) = await held.rows(
        "SELECT from_email, classification FROM email_messages WHERE id = :i", i=email.email_id
    )
    assert row.classification == "dispute"
    # The new customer's address is not a contact yet (the live case). The corpus dates its
    # mail around its own "today" (CORPUS.json as_of_date), which falls behind the real
    # clock: this email arrived yesterday, inside the 30-day window whatever day CI runs.
    await held.execute("DELETE FROM contacts WHERE email = :e", e=row.from_email.lower())
    await held.execute(
        "UPDATE email_messages SET received_at = now() - interval '1 day' WHERE id = :i",
        i=email.email_id,
    )
    gate = await ActivityEnvironment().run(st.activities().email_sender_gate, email)
    assert (gate.outcome, await held.state()) == ("blocked", ("needs_review", "open"))
    return held


@pytest.fixture
async def held() -> AsyncIterator[Held]:
    async with running_app() as app:
        await app.state.redis.flushdb()
        h = await _hold(app)
        yield h
        await drop_tenant(app, h.st.tenant_id, TABLES)
        await app.state.redis.flushdb()


class StubAgent:
    """`recommend_dispute` and `embed_dispute` by their names (not this file's subject); the
    dispute stays `investigating`, so the triage ends instead of waiting for a person."""

    @activity.defn(name="recommend_dispute")
    async def recommend_dispute(self, ref: DisputeRef) -> DisputeRecommended:
        return DisputeRecommended(ref.dispute_id, "recommended", "request_evidence", False)

    @activity.defn(name="embed_dispute")
    async def embed_dispute(self, ref: DisputeRef) -> EmbeddedDispute:
        return EmbeddedDispute(ref.dispute_id, "unchanged")


async def _erp_sync_workflow(h: Held, env: WorkflowEnvironment, run: str) -> None:
    """One `ErpSync` with the production activities; waits for the re-run and its triage."""
    sessions = h.st.app.state.sessionmaker
    kms = kms_from_settings(h.st.app.state.settings)
    agent = StubAgent()
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.WF_QUEUE,
                workflows=[ErpSync, EmailIngest, DisputeTriage],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.IO_QUEUE,
                activities=[
                    *ErpActivities(sessions, kms, allow_fake=True).all(),
                    *BankActivities(sessions).all(),
                    *h.st.activities().all(),
                    *DisputeActivities(sessions).all(),
                ],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.LLM_QUEUE,
                activities=[
                    *h.st.ai_activities().all(),
                    agent.recommend_dispute,
                    agent.embed_dispute,
                ],
            )
        )
        await env.client.execute_workflow(
            ErpSync.run,
            ErpSyncRef(h.tenant, str(h.erp_connection)),
            id=f"{h.tenant}:erp-sync:{h.erp_connection}:{run}",
            task_queue=p.WF_QUEUE,
        )
        connection = str(h.st.connection_id)
        rerun = env.client.get_workflow_handle(
            email_recheck_workflow_id(h.tenant, connection, MESSAGE)
        )
        await rerun.result()
        dispute_id = uuid.uuid5(DISPUTE_NAMESPACE, f"{h.tenant}:{h.email.email_id}")
        await env.client.get_workflow_handle(
            dispute_workflow_id(h.tenant, str(dispute_id))
        ).result()


async def test_the_erp_sync_releases_the_held_email_and_its_dispute_opens_once(
    held: Held,
) -> None:
    h = held
    async with await WorkflowEnvironment.start_time_skipping() as env:
        await _erp_sync_workflow(h, env, "first")
        (email,) = await h.rows(
            "SELECT status FROM email_messages WHERE id = :i", i=h.email.email_id
        )
        assert email.status == "extracted"  # the recorded facts: valid
        (dispute,) = await h.rows("SELECT source_email_id, status FROM disputes")
        assert (str(dispute.source_email_id), dispute.status) == (h.email.email_id, "investigating")
        (task,) = await h.rows("SELECT id, status, details FROM ar_tasks")
        assert task.status == "done"
        assert task.details["resolution_code"] == "sender_added_by_erp_sync"
        assert task.details["resolution"] == sender.RECHECK_RESOLUTION
        assert task.details["reason"] == "unverified_sender"  # what it was, kept
        audit = await h.rows(
            "SELECT subject_id, details FROM audit_log WHERE action = 'email.sender_rechecked'"
        )
        assert [(str(a.subject_id), a.details["task_id"]) for a in audit] == [
            (h.email.email_id, str(task.id))
        ]
        assert audit[0].details["resolution"] == sender.RECHECK_RESOLUTION
        events = await h.rows(
            "SELECT event_type, payload FROM outbox WHERE event_type IN"
            " ('ar.email.sender_verified', 'ar.dispute.opened')"
        )
        assert sorted(e.event_type for e in events) == [
            "ar.dispute.opened",
            "ar.email.sender_verified",
        ]
        verified = next(e for e in events if e.event_type == "ar.email.sender_verified")
        assert verified.payload == {
            "reason": "sender_added_by_erp_sync",
            "email_id": h.email.email_id,
            "task_id": str(task.id),
            "classification": "dispute",
        }
        # A second sync: nothing held, nothing pending, nothing new.
        await _erp_sync_workflow(h, env, "second")
    assert len(await h.rows("SELECT id FROM disputes")) == 1
    assert (
        len(await h.rows("SELECT seq FROM audit_log WHERE action = 'email.sender_rechecked'")) == 1
    )
    events = await h.rows("SELECT id FROM outbox WHERE event_type = 'ar.email.sender_verified'")
    assert len(events) == 1
    assert await h.release() == []


async def test_released_once_and_returned_until_re_run(held: Held) -> None:
    """The activity alone: the ERP adds the sender → released, with its audit row and event;
    called again before the re-run stored facts → the same email comes back (so a sync that
    died before starting the run is made good), but nothing is written twice."""
    h = held
    assert await h.release() == []  # the sender is still unknown
    await h.sync_erp()
    assert await h.release() == [MESSAGE]
    assert await h.state() == ("classified", "done")
    assert await h.release() == [MESSAGE]  # released before, not re-run yet
    assert (
        len(await h.rows("SELECT seq FROM audit_log WHERE action = 'email.sender_rechecked'")) == 1
    )
    assert (
        len(await h.rows("SELECT id FROM outbox WHERE event_type = 'ar.email.sender_verified'"))
        == 1
    )


async def test_two_syncs_at_once_release_it_once(held: Held) -> None:
    h = held
    await h.sync_erp()
    sessions = h.st.app.state.sessionmaker
    first, second = await asyncio.gather(
        sender.release_known_senders(sessions, h.st.tenant_id),
        sender.release_known_senders(sessions, h.st.tenant_id),
    )
    # One released it; the other waited on the row lock and then found it released (it may
    # list it as pending: its run's workflow id refuses a second start).
    assert [str(r.email_id) for r in first + second].count(h.email.email_id) in (1, 2)
    assert (
        len(await h.rows("SELECT seq FROM audit_log WHERE action = 'email.sender_rechecked'")) == 1
    )
    assert (
        len(await h.rows("SELECT id FROM outbox WHERE event_type = 'ar.email.sender_verified'"))
        == 1
    )
    assert await h.state() == ("classified", "done")


async def test_an_email_older_than_30_days_stays_for_a_person(held: Held) -> None:
    h = held
    await h.execute(
        "UPDATE email_messages SET received_at = now() - interval '31 days' WHERE id = :i",
        i=h.email.email_id,
    )
    await h.sync_erp()
    assert await h.release() == []
    assert await h.state() == ("needs_review", "open")


async def test_an_email_a_person_handled_is_left_alone(held: Held) -> None:
    h = held
    await h.execute("UPDATE ar_tasks SET status = 'done'")  # a person closed the task
    await h.sync_erp()
    assert await h.release() == []
    assert await h.state() == ("needs_review", "done")
    assert await h.rows("SELECT seq FROM audit_log WHERE action = 'email.sender_rechecked'") == []


async def test_a_contact_typed_in_by_hand_is_no_erp_fact(held: Held) -> None:
    """Only the ERP's contacts release (the resolution says so); a person who adds one by hand
    handles the email by hand."""
    h = held
    await h.sync_erp()
    await h.execute("UPDATE contacts SET source = 'manual'")
    assert await h.release() == []
    assert await h.state() == ("needs_review", "open")


async def test_another_tenants_contact_releases_nothing_here(held: Held) -> None:
    """Tenant B's ERP knows the address (all corpus contacts); tenant A's still does not:
    A's email stays held (RLS: A's release reads A's contacts only), and B has nothing."""
    h = held
    app = h.st.app
    other = await _tenant_with_mailbox(app)
    try:
        await run_erp_sync(
            app.state.sessionmaker, other.tenant_id, other.connection_id, FakeErpConnector()
        )
        (sender_of,) = await h.rows(
            "SELECT from_email FROM email_messages WHERE id = :i", i=h.email.email_id
        )
        async with tenant_transaction(app.state.sessionmaker, other.tenant_id) as s:
            known = (
                await s.execute(
                    text("SELECT count(*) FROM contacts WHERE email = :e"),
                    {"e": sender_of.from_email.lower()},
                )
            ).scalar_one()
        assert known == 1  # B has the address
        assert await h.release() == []
        assert await h.state() == ("needs_review", "open")
        assert await sender.release_known_senders(app.state.sessionmaker, other.tenant_id) == []
    finally:
        await drop_tenant(app, other.tenant_id, TABLES)
