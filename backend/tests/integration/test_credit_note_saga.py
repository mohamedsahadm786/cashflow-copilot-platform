"""Dispute approvals and the CreditNoteSaga against Postgres + Redis (phase 3.7).

**The proof (BUILD_PLAN 3.7)**, `test_approve_credit_resolve_reply_and_send_end_to_end`: a
recommended dispute (Al Noor Medical, INV-2026-0076, a full credit of AED 2,400) and its
`DisputeTriage`, on the time-skipping server with the production workflows and activities,
the fake ERP (the demo corpus, the same instance across retries), the fake mailbox writing to
a temporary `var/sent_mail`, and the real outbox → signaller relay:
approve over HTTP → the signal wakes the triage → `CreditNoteSaga`: the credit note in the
ERP (ref = the dispute's number) → resolved (outbox `ar.credit_note.issued`,
`ar.dispute.resolved`) → the reply drafted in Arabic (the sender wrote in Arabic) to the
allowlisted sender → approved over HTTP by another person → sent: one `.eml` file.

Then the rules, each on its own: an ERP that stays down → `needs_manual_action` + a task
holding the reference, no reversal; the allowlist and the per-contact cap block a send; a
retried create makes ONE credit note (the ERP's ref lookup); the two-person rule on a credit
over the analyst's limit; a modify above the open amount is refused; a rejection closes the
dispute with no action; an MLS `RE` → a task, not resolved. No model is called: the
recommendation is stored by the test, and the agent's activity finds nothing to do.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio import activity
from temporalio.client import Client, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.auth.approvals import seed_default_limits
from cashflow.connectors.base import CreditNoteDTO, ErpConnector, TransientConnectorError
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind, LlmMode, Role
from cashflow.disputes import credit
from cashflow.disputes.triage import dispute_id_for
from cashflow.events.bus import consume_once, dispatch_once
from cashflow.events.signaller import Signaller
from cashflow.llm.gateway import build_gateway
from cashflow.mail import outbound
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows import policies as p
from cashflow.workflows.credit_activities import CreditNoteActivities, mailbox_opener
from cashflow.workflows.credit_notes import CreditNoteSaga, credit_note_workflow_id
from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.types import (
    DisputeRef,
    EInvoiceStatusSignal,
    EmbeddedDispute,
    SagaResult,
    TriageRef,
)
from tests.integration.helpers import (
    REDIS_TEST_URL,
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
    settings_for_tests,
)

pytestmark = pytest.mark.integration

TABLES = (
    "outbound_messages",
    "credit_notes",
    "dispute_evidence",
    "disputes",
    "embeddings",
    "llm_usage",
    "event_deliveries",
    "inbox",
    "outbox",
    "idempotency_keys",
    "approvals",
    "ar_tasks",
    "email_messages",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "dual_approval_rules",
    "approval_limits",
    "users",
    "connections",
)
PEOPLE = {"priya": Role.ANALYST, "noura": Role.ANALYST, "omar": Role.CONTROLLER}
INVOICE = "INV-2026-0076"  # Al Noor Medical, AED 24,085.00 open (the running example)
SENDER = "aisha.khoury@alnoormedical.example.com"  # an allowlisted Al Noor contact


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class DownErp(FakeErpConnector):
    """The corpus ERP, but creating a credit note always times out."""

    async def create_credit_note(self, *args: Any, **kw: Any) -> Any:
        self.credit_note_calls += 1
        raise TransientConnectorError("Odoo account.move.create: timed out")


@dataclass
class World:
    app: FastAPI
    tenant_id: uuid.UUID
    users: dict[str, uuid.UUID]
    mail_connection: uuid.UUID
    erp: FakeErpConnector = field(default_factory=FakeErpConnector)
    n: int = 0

    @property
    def sessions(self) -> Any:
        return self.app.state.sessionmaker

    def auth(self, who: str, key: str | None = None) -> dict[str, str]:
        headers = bearer(self.app, self.users[who], self.tenant_id, PEOPLE[who])
        return headers | {"Idempotency-Key": key or uuid.uuid4().hex}

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def one(self, sql: str, **params: object) -> Any:
        rows = await self.rows(sql, **params)
        assert len(rows) == 1, rows
        return rows[0]

    async def exec(self, sql: str, **params: object) -> None:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            await s.execute(text(sql), params)

    async def open_erp(self, s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector:
        return self.erp

    async def dispute(
        self,
        *,
        claimed: str | None,
        action: str,
        amount: str | None,
        invoice: str = INVOICE,
        sender: str = SENDER,
        language: str = "ar",
    ) -> uuid.UUID:
        """A recommended dispute from an email of `sender`, as the 3.6 triage leaves it."""
        self.n += 1
        email_id = uuid.uuid4()
        dispute_id = dispute_id_for(str(self.tenant_id), str(email_id))
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            await s.execute(
                text(
                    "INSERT INTO email_messages (id, tenant_id, connection_id,"
                    " provider_message_id, from_email, subject, received_at, object_key,"
                    " size_bytes, sha256, body_text, language, classification, status)"
                    " VALUES (:id, :t, :c, :pm, :f, 'Damaged items', now(), 'k', 10, :h,"
                    " 'x', :lang, 'dispute', 'processed')"
                ),
                {
                    "id": email_id,
                    "t": self.tenant_id,
                    "c": self.mail_connection,
                    "pm": f"pm-{email_id.hex[:12]}",
                    "f": sender,
                    "h": uuid.uuid4().hex * 2,
                    "lang": language,
                },
            )
            inv = (
                await s.execute(
                    text("SELECT id, customer_id FROM invoices WHERE number = :n"), {"n": invoice}
                )
            ).one()
            recommendation: dict[str, Any] = {
                "action": action,
                "amount": amount,
                "rationale": "Damaged on delivery, reported within the MSA window.",
                "claims": [],
                "stop_reason": "answered",
                "validation_errors": [],
                "escalation_required": False,
                "needs_role": None,
                "above_every_limit": False,
                "evidence": [],
            }
            await s.execute(
                text(
                    "INSERT INTO disputes (id, tenant_id, ref, customer_id, invoice_id,"
                    " source_email_id, claim_type, claimed_amount, status, opened_on,"
                    " recommendation, recommended_amount, workflow_id)"
                    " VALUES (:id, :t, :ref, :c, :i, :e, 'damaged_goods', :claimed,"
                    " 'recommended', :day, CAST(:rec AS jsonb), :amount, :wf)"
                ),
                {
                    "id": dispute_id,
                    "t": self.tenant_id,
                    "ref": f"D-2026-{self.n:04d}",
                    "c": inv.customer_id,
                    "i": inv.id,
                    "e": email_id,
                    "claimed": None if claimed is None else Decimal(claimed),
                    "day": dt.date(2026, 11, 20),
                    "rec": json.dumps(recommendation),
                    "amount": None if amount is None else Decimal(amount),
                    "wf": dispute_workflow_id(str(self.tenant_id), str(dispute_id)),
                },
            )
        return dispute_id

    async def email_of(self, dispute_id: uuid.UUID) -> uuid.UUID:
        row = await self.one("SELECT source_email_id FROM disputes WHERE id = :d", d=dispute_id)
        return uuid.UUID(str(row.source_email_id))


@pytest.fixture
async def world() -> AsyncIterator[World]:
    r = Redis.from_url(REDIS_TEST_URL)
    await r.flushdb()
    async with running_app() as app:
        tid = uuid.uuid4()
        users: dict[str, uuid.UUID] = {}
        kms = kms_from_settings(app.state.settings)
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :n)"),
                {"i": tid, "s": f"cns-{tid.hex[:8]}", "n": "Rimalcrest Distribution LLC"},
            )
            for name, role in PEOPLE.items():
                users[name] = (
                    await s.execute(
                        text(
                            "INSERT INTO users (tenant_id, email, display_name, role)"
                            " VALUES (:t, :e, :n, :r) RETURNING id"
                        ),
                        {"t": tid, "e": f"{name}@example.ae", "n": name, "r": role.value},
                    )
                ).scalar_one()
            await seed_default_limits(s, tid)
            erp_conn = await create_connection(
                s,
                kms,
                tenant_id=tid,
                kind=ConnectionKind.ODOO,
                display_name="ERP",
                config={"url": "fake://corpus"},
                secret=None,
            )
            mail_conn = await create_connection(
                s,
                kms,
                tenant_id=tid,
                kind=ConnectionKind.GMAIL,
                display_name="AR mailbox",
                config={"url": "fake://corpus", "mailbox": f"ar-{tid.hex[:8]}@example.com"},
                secret=None,
            )
        w = World(app, tid, users, mail_conn.id)
        await run_erp_sync(app.state.sessionmaker, tid, erp_conn.id, w.erp)
        yield w
        await drop_tenant(app, tid, TABLES)
    await r.flushdb()
    await r.aclose()


# ------------------------------------------------------------------ the workers
class NoEmbedding(DisputeAiActivities):
    """The local embedding model is not loaded in tests (2.7 GB); indexing is best effort
    and has its own tests (3.4)."""

    @activity.defn(name="embed_dispute")
    async def embed_dispute(self, ref: DisputeRef) -> EmbeddedDispute:
        return EmbeddedDispute(ref.dispute_id, "unchanged")


@asynccontextmanager
async def workers(env: WorkflowEnvironment, w: World, sent: Path) -> AsyncIterator[None]:
    gateway = build_gateway(
        settings_for_tests(llm_mode=LlmMode.REPLAY), w.sessions, w.app.state.redis, providers={}
    )
    saga = CreditNoteActivities(
        w.sessions,
        w.open_erp,
        mailbox_opener(allow_fake=True, kms=None, gmail=None, sent_mail_root=sent),
    )
    ai = NoEmbedding(w.sessions, gateway)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.WF_QUEUE, workflows=[DisputeTriage, CreditNoteSaga])
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.IO_QUEUE,
                activities=[*DisputeActivities(w.sessions).all(), *saga.all()],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.LLM_QUEUE,
                activities=[ai.recommend_dispute, ai.embed_dispute],
            )
        )
        yield


async def relay(w: World, temporal: Client) -> None:
    """The Postgres-mode bus, once: outbox → deliveries → the signaller → Temporal."""
    while await dispatch_once(w.sessions):
        pass
    while await consume_once(w.sessions, Signaller(temporal)):
        pass


async def until(handle: WorkflowHandle[Any, Any], *statuses: str) -> str:
    for _ in range(400):
        with contextlib.suppress(Exception):  # not started yet
            status = str(await handle.query("status"))
            if status in statuses:
                return status
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {statuses}")


async def start_triage(
    env: WorkflowEnvironment, w: World, d: uuid.UUID
) -> WorkflowHandle[Any, Any]:
    t = str(w.tenant_id)
    return await env.client.start_workflow(
        DisputeTriage.run,
        TriageRef(t, str(await w.email_of(d)), str(d)),
        id=dispute_workflow_id(t, str(d)),
        task_queue=p.WF_QUEUE,
    )


async def events(w: World, kind: str) -> list[Any]:
    return await w.rows("SELECT payload FROM outbox WHERE event_type = :k", k=kind)


# ------------------------------------------------------------------ the proof
async def test_approve_credit_resolve_reply_and_send_end_to_end(
    world: World, tmp_path: Path
) -> None:
    w, t = world, str(world.tenant_id)
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        workers(env, w, tmp_path),
        client(w.app) as c,
    ):
        triage = await start_triage(env, w, d)
        await until(triage, "recommended")  # waiting for a person: nothing happened yet
        assert await w.rows("SELECT id FROM credit_notes") == []

        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"), json={})
        assert r.status_code == 200, r.text
        assert (r.json()["outcome"], r.json()["dispute_status"]) == ("approved", "approved")
        await relay(w, env.client)

        saga = env.client.get_workflow_handle(
            credit_note_workflow_id(t, str(d)), result_type=SagaResult
        )
        await until(saga, "awaiting_reply_approval")
        note = await w.one("SELECT status, erp_ref, erp_id, number, amount FROM credit_notes")
        assert (note.status, note.erp_ref, note.amount) == (
            "created_in_erp",
            "D-2026-0001",
            Decimal("2400.00"),
        )
        assert w.erp.credit_notes["D-2026-0001"].erp_id == note.erp_id  # in the ERP, by ref
        dispute = await w.one("SELECT status, outcome, resolved_amount FROM disputes")
        assert tuple(dispute) == ("resolved", "credit_note", Decimal("2400.00"))
        inv = await w.one("SELECT open_amount, status FROM invoices WHERE number = :n", n=INVOICE)
        assert tuple(inv) == (Decimal("21685.00"), "partially_paid")
        message = await w.one(
            "SELECT id, status, to_email, language, subject, body FROM outbound_messages"
        )
        assert (message.status, message.to_email, message.language) == ("draft", SENDER, "ar")
        assert "2,400.00 درهم إماراتي" in message.body and note.number in message.subject
        assert list(tmp_path.rglob("*.eml")) == []  # nothing is sent from draft

        r = await c.post(
            f"/api/v1/outbound-messages/{message.id}/approve", headers=w.auth("noura"), json={}
        )
        assert r.status_code == 200 and r.json()["outcome"] == "approved", r.text
        await relay(w, env.client)
        result = await saga.result()
        await triage.result()

    assert result == SagaResult("sent", result.credit_note_id, str(message.id))
    [sent_file] = list((tmp_path / t).glob("*.eml"))
    assert sent_file.name == f"{message.id}.eml"
    assert "Content-Type: text/plain" in sent_file.read_text(encoding="utf-8", errors="replace")
    sent = await w.one("SELECT status, provider_message_id, sent_at FROM outbound_messages")
    assert sent.status == "sent" and sent.provider_message_id and sent.sent_at
    assert len(await events(w, "ar.credit_note.issued")) == 1
    assert len(await events(w, "ar.dispute.resolved")) == 1
    actions = {r.action for r in await w.rows("SELECT action FROM audit_log")}
    assert {
        "credit_note.approved",
        "dispute.decided",
        "credit_note.created_in_erp",
        "credit_note.einvoice_not_connected",
        "dispute.resolved",
        "outbound_message.drafted",
        "outbound_message.approved",
        "outbound_message.sent",
    } <= actions
    async with client(w.app) as c:
        detail = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("omar"))).json()
    assert detail["credit_note"]["number"] == note.number
    assert detail["messages"][0]["status"] == "sent"
    assert [a["user_id"] for a in detail["approvals"]] == [str(w.users["priya"])]


# ------------------------------------------------------------------ failures
async def test_an_erp_that_stays_down_is_a_manual_task_and_nothing_is_reversed(
    world: World, tmp_path: Path
) -> None:
    w = world
    w.erp = DownErp()
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    async with await WorkflowEnvironment.start_time_skipping() as env, workers(env, w, tmp_path):
        async with client(w.app) as c:
            r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"), json={})
        assert r.status_code == 200, r.text
        triage = await start_triage(env, w, d)
        await triage.result()
    assert w.erp.credit_note_calls == p.CONNECTOR_RETRY.maximum_attempts
    assert (await w.one("SELECT status FROM disputes")).status == "needs_manual_action"
    assert (await w.one("SELECT status FROM credit_notes")).status == "requested"  # untouched
    task = await w.one("SELECT kind, details FROM ar_tasks")
    assert task.kind == "manual_action"
    assert (task.details["reason"], task.details["erp_ref"]) == (
        "saga_create_unknown",
        "D-2026-0001",
    )
    assert await w.rows("SELECT id FROM outbound_messages") == []
    # 5.1 (outbox review): the compensation is announced once, with the task it opened.
    [row] = await events(w, "ar.dispute.saga_failed")
    failed = row.payload
    assert (failed["dispute_id"], failed["status"]) == (str(d), "needs_manual_action")
    assert failed["stage"] == "create_unknown" and "error" not in failed


async def test_a_retried_create_makes_one_credit_note(world: World) -> None:
    w = world
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    async with client(w.app) as c:
        assert (await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))).is_success
    # The ERP created it, but our commit was lost (a crash): the next attempt finds it by ref.
    note = await w.one("SELECT erp_ref, amount, reason, invoice_id FROM credit_notes")
    erp_invoice = (
        await w.one("SELECT erp_id FROM invoices WHERE id = :i", i=note.invoice_id)
    ).erp_id
    await w.erp.create_credit_note(
        CreditNoteDTO(erp_invoice, note.amount, note.reason), note.erp_ref
    )
    first = await credit.create_in_erp(w.sessions, w.open_erp, w.tenant_id, d)
    again = await credit.create_in_erp(w.sessions, w.open_erp, w.tenant_id, d)
    assert (first.outcome, again.outcome) == ("created", "existing")
    assert len(w.erp.credit_notes) == 1 and w.erp.credit_note_calls == 2  # 1 lost + 1 found
    [audit_row] = await w.rows(
        "SELECT details FROM audit_log WHERE action = 'credit_note.created_in_erp'"
    )
    assert audit_row.details["created"] is False  # the ERP already had it
    erp_open = w.erp.invoices[erp_invoice].open_amount
    assert erp_open == Decimal("24085.00") - Decimal("2400.00")  # credited once


async def _drafted(w: World, d: uuid.UUID) -> uuid.UUID:
    async with client(w.app) as c:
        assert (await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))).is_success
    assert (await credit.create_in_erp(w.sessions, w.open_erp, w.tenant_id, d)).outcome == "created"
    await credit.einvoice_mode(w.sessions, w.tenant_id, d)
    await credit.resolve(w.sessions, w.tenant_id, d)
    drafted = await credit.draft_reply(w.sessions, w.tenant_id, d)
    assert drafted.message_id is not None
    message_id = uuid.UUID(drafted.message_id)
    async with client(w.app) as c:
        r = await c.post(f"/api/v1/outbound-messages/{message_id}/approve", headers=w.auth("noura"))
    assert r.status_code == 200, r.text
    # 5.1 (outbox review): the draft and the decision on it are each announced once.
    for kind in ("ar.outbound_message.drafted", "ar.outbound_message.decided"):
        mine = [e for e in await events(w, kind) if e.payload["message_id"] == str(message_id)]
        assert len(mine) == 1, kind
    return message_id


async def test_a_contact_taken_off_the_allowlist_is_blocked_at_send(
    world: World, tmp_path: Path
) -> None:
    w = world
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    message_id = await _drafted(w, d)
    await w.exec("UPDATE contacts SET is_allowlisted = false WHERE email = :e", e=SENDER)
    opener = mailbox_opener(allow_fake=True, kms=None, gmail=None, sent_mail_root=tmp_path)
    sent = await outbound.send_message(w.sessions, w.tenant_id, message_id, opener)
    assert (sent.outcome, sent.reason) == ("blocked", "not_allowlisted")
    row = await w.one("SELECT status, blocked_reason FROM outbound_messages")
    assert tuple(row) == ("blocked", "not_allowlisted")
    assert list(tmp_path.rglob("*.eml")) == []
    assert len(await events(w, "ar.outbound_message.blocked")) == 1
    assert await w.rows("SELECT seq FROM audit_log WHERE action = 'outbound_message.blocked'")


async def test_the_fourth_email_to_one_contact_in_a_day_is_blocked(
    world: World, tmp_path: Path
) -> None:
    w = world
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    message_id = await _drafted(w, d)
    # Three messages to the same address already went out today (other disputes).
    contact = await w.one("SELECT id, customer_id FROM contacts WHERE email = :e", e=SENDER)
    for _ in range(3):
        other = await w.dispute(claimed=None, action="request_evidence", amount=None)
        await w.exec(
            "INSERT INTO outbound_messages (tenant_id, dispute_id, to_contact_id, to_email,"
            " subject, body, language, template, status, approved_by, send_started_at,"
            " sent_at, provider_message_id) VALUES (:t, :d, :c, :e, 's', 'b', 'en', 'x',"
            " 'sent', :u, now(), now(), :pm)",
            t=w.tenant_id,
            d=other,
            c=contact.id,
            e=SENDER,
            u=w.users["noura"],
            pm=uuid.uuid4().hex,
        )
    opener = mailbox_opener(allow_fake=True, kms=None, gmail=None, sent_mail_root=tmp_path)
    sent = await outbound.send_message(w.sessions, w.tenant_id, message_id, opener)
    assert (sent.outcome, sent.reason) == ("blocked", "contact_daily_cap")
    assert list(tmp_path.rglob("*.eml")) == []


async def test_a_send_is_idempotent(world: World, tmp_path: Path) -> None:
    w = world
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    message_id = await _drafted(w, d)
    opener = mailbox_opener(allow_fake=True, kms=None, gmail=None, sent_mail_root=tmp_path)
    first = await outbound.send_message(w.sessions, w.tenant_id, message_id, opener)
    again = await outbound.send_message(w.sessions, w.tenant_id, message_id, opener)
    assert (first.outcome, again.outcome) == ("sent", "already_sent")
    # A crash after the provider sent but before we recorded it: `sending` again → the
    # mailbox finds the key and sends nothing new.
    await w.exec("UPDATE outbound_messages SET status = 'sending', sent_at = NULL")
    retried = await outbound.send_message(w.sessions, w.tenant_id, message_id, opener)
    assert retried.outcome == "sent"
    assert len(list(tmp_path.rglob("*.eml"))) == 1


# ------------------------------------------------------------------ the decision rules
async def test_a_credit_over_the_analysts_limit_needs_a_second_person(world: World) -> None:
    w = world
    d = await w.dispute(claimed="12000.00", action="full_credit", amount="12000.00")
    async with client(w.app) as c:
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["outcome"], body["step"], body["needs_role"]) == (
            "awaiting_controller",
            1,
            "controller",
        )
        assert await w.rows("SELECT id FROM credit_notes") == []  # nothing yet
        again = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
        assert again.status_code == 403 and again.json()["type"].endswith("maker-checker")
        noura = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("noura"))
        assert noura.status_code == 403  # over her limit too: two small limits never add up
        key = uuid.uuid4().hex
        omar = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar", key))
        assert omar.status_code == 200, omar.text
        assert (omar.json()["outcome"], omar.json()["step"]) == ("approved", 2)
        # A retried click (same key) gets the stored answer, not a second decision...
        replay = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar", key))
        assert replay.status_code == 200 and replay.headers["Idempotent-Replayed"] == "true"
        # ...and a new click finds nothing waiting.
        late = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar"))
        assert late.status_code == 409
    assert (await w.one("SELECT status FROM credit_notes")).status == "requested"
    assert (await w.one("SELECT status FROM disputes")).status == "approved"
    rows = await w.rows("SELECT step, is_final FROM approvals ORDER BY step")
    assert [tuple(r) for r in rows] == [(1, False), (2, True)]


async def test_dual_approval_on_credit_notes_needs_two_analysts(world: World) -> None:
    """3.7b: with the tenant's dual-approval amount for credit notes at AED 1,000, a credit
    of AED 2,400 (within an analyst's AED 5,000) needs two different people."""
    w = world
    await w.exec(
        "INSERT INTO dual_approval_rules (tenant_id, action_type, above_amount)"
        " VALUES (:t, 'credit_note', 1000.00)",
        t=w.tenant_id,
    )
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    async with client(w.app) as c:
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["outcome"], body["step"], body["dual_approval"]) == (
            "awaiting_controller",
            1,
            True,
        )
        assert body["needs_role"] == "analyst"  # any other analyst may finish it
        assert await w.rows("SELECT id FROM credit_notes") == []
        again = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
        assert again.status_code == 403 and again.json()["type"].endswith("maker-checker")
        noura = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("noura"))
        assert noura.status_code == 200, noura.text
        assert (noura.json()["outcome"], noura.json()["step"]) == ("approved", 2)
    assert (await w.one("SELECT status FROM credit_notes")).status == "requested"
    rows = await w.rows("SELECT user_id, step, is_final FROM approvals ORDER BY step")
    assert [tuple(r) for r in rows] == [
        (w.users["priya"], 1, False),
        (w.users["noura"], 2, True),
    ]


async def test_strict_dual_approval_refuses_an_analyst_over_her_limit(world: World) -> None:
    """3.7b follow-up: strict is ON by default. Above the AED 1,000 dual amount, a credit of
    AED 8,000 is over an analyst's AED 5,000, so her first approval is refused and nothing
    is recorded; a controller (AED 50,000) gives step 1 and the screen knows it was him."""
    w = world
    await w.exec(
        "INSERT INTO dual_approval_rules (tenant_id, action_type, above_amount)"
        " VALUES (:t, 'credit_note', 1000.00)",
        t=w.tenant_id,
    )
    d = await w.dispute(claimed="8000.00", action="full_credit", amount="8000.00")
    async with client(w.app) as c:
        seen = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("priya"))).json()
        assert seen["approve_blocked_reason"].startswith(
            "Above 1,000.00 AED this company needs two people who can each approve this amount"
        )
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
        assert r.status_code == 403, r.text
        assert r.json()["type"].endswith("not-authorised-for-dual-approval")
        assert await w.rows("SELECT 1 FROM approvals") == []
        assert (await w.one("SELECT status FROM disputes")).status == "recommended"

        omar = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar"))
        assert omar.status_code == 200, omar.text
        assert (omar.json()["step"], omar.json()["dual_approval"]) == (1, True)
        mine = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("omar"))).json()
        theirs = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("noura"))).json()
    assert (mine["approved_step1_by_me"], theirs["approved_step1_by_me"]) == (True, False)
    assert mine["approve_blocked_reason"] is None


async def test_the_dispute_screen_knows_the_final_approval_is_over_my_limit(world: World) -> None:
    """Step 1 by an analyst on a AED 12,000 credit; the other analyst (AED 5,000) gets the
    reason before the click, a controller (AED 50,000) doesn't."""
    w = world
    d = await w.dispute(claimed="12000.00", action="full_credit", amount="12000.00")
    async with client(w.app) as c:
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
        assert r.json()["outcome"] == "awaiting_controller", r.text
        noura = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("noura"))).json()
        omar = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("omar"))).json()
    assert noura["approve_blocked_reason"] == (
        "This needs a final approval from someone whose limit covers AED 12,000.00;"
        " your limit is AED 5,000.00 (analyst)."
    )
    assert noura["above_every_limit"] is False
    assert (omar["approve_blocked_reason"], omar["above_every_limit"]) == (None, False)


async def test_the_dispute_screen_knows_a_credit_is_above_every_limit(world: World) -> None:
    """Credit-note limits lowered to AED 5,000 / 10,000: a AED 12,000 credit is above every
    limit; the flag and the highest limit, then the unchanged approve makes the ERP task."""
    w = world
    await w.exec(
        "UPDATE approval_limits SET max_amount = 10000.00"
        " WHERE tenant_id = :t AND action_type = 'credit_note' AND role = 'controller'",
        t=w.tenant_id,
    )
    d = await w.dispute(claimed="12000.00", action="full_credit", amount="12000.00")
    async with client(w.app) as c:
        seen = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("omar"))).json()
        assert (seen["above_every_limit"], seen["highest_approval_limit"]) == (True, "10000.00")
        assert seen["approve_blocked_reason"] is None
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar"))
        assert r.status_code == 200 and r.json()["outcome"] == "needs_manual_action", r.text
        after = (await c.get(f"/api/v1/disputes/{d}", headers=w.auth("omar"))).json()
    assert after["status"] == "needs_manual_action"
    assert (after["above_every_limit"], after["highest_approval_limit"]) == (False, None)
    assert await w.rows("SELECT id FROM credit_notes") == []


async def test_a_modify_above_the_open_amount_is_refused(world: World) -> None:
    w = world
    d = await w.dispute(claimed=None, action="partial_credit", amount="1000.00")
    async with client(w.app) as c:
        too_much = {"modify": {"action": "partial_credit", "amount": "24085.01"}}
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar"), json=too_much)
        assert r.status_code == 422 and r.json()["type"].endswith("invalid-decision"), r.text
        assert "still owes" in r.json()["detail"]
        no_amount = {"modify": {"action": "reject_claim", "amount": "10.00"}}
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar"), json=no_amount)
        assert r.status_code == 422
        ok = {"modify": {"action": "partial_credit", "amount": "800.00"}}
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("omar"), json=ok)
        assert r.status_code == 200, r.text
    assert (await w.one("SELECT amount FROM credit_notes")).amount == Decimal("800.00")
    assert await w.rows("SELECT id FROM approvals WHERE amount = 24085.01") == []


async def test_reject_closes_the_dispute_with_no_action(world: World) -> None:
    w = world
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    async with client(w.app) as c:
        r = await c.post(
            f"/api/v1/disputes/{d}/reject", headers=w.auth("priya"), json={"comment": "no"}
        )
        assert r.status_code == 200, r.text
        listed = await c.get("/api/v1/disputes?status=closed_no_action", headers=w.auth("omar"))
    row = await w.one("SELECT status, outcome FROM disputes")
    assert tuple(row) == ("closed_no_action", "no_action")
    assert await w.rows("SELECT id FROM credit_notes") == []
    assert [i["id"] for i in listed.json()["items"]] == [str(d)]
    assert len(await events(w, "ar.dispute.decided")) == 1


async def test_accepted_request_for_evidence_waits_and_credits_nothing(world: World) -> None:
    w = world
    d = await w.dispute(claimed=None, action="request_evidence", amount=None)
    async with client(w.app) as c:
        r = await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))
    assert r.status_code == 200 and r.json()["dispute_status"] == "awaiting_evidence"
    assert await w.rows("SELECT id FROM credit_notes") == []


async def test_a_rejected_einvoice_is_a_task_and_the_dispute_stays_open(
    world: World, tmp_path: Path
) -> None:
    w = world
    async with tenant_transaction(w.sessions, w.tenant_id) as s:
        await create_connection(
            s,
            kms_from_settings(w.app.state.settings),
            tenant_id=w.tenant_id,
            kind=ConnectionKind.ASP,
            display_name="ASP",
            config={"url": "fake://asp"},
            secret=None,
        )
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    t = str(w.tenant_id)
    async with client(w.app) as c:
        assert (await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))).is_success
    async with await WorkflowEnvironment.start_time_skipping() as env, workers(env, w, tmp_path):
        saga = await env.client.start_workflow(
            CreditNoteSaga.run,
            DisputeRef(t, str(d)),
            id=credit_note_workflow_id(t, str(d)),
            task_queue=p.WF_QUEUE,
        )
        await until(saga, "awaiting_einvoice_status")
        assert (await w.one("SELECT status FROM credit_notes")).status == "e_invoice_submitted"
        await saga.signal(CreditNoteSaga.einvoice_status, EInvoiceStatusSignal("mls-1", "RE", "BV"))
        result = await saga.result()
    assert result.outcome == "einvoice_rejected"
    note = await w.one("SELECT status, mls_code FROM credit_notes")
    assert tuple(note) == ("rejected", "RE")
    assert (await w.one("SELECT status FROM disputes")).status == "approved"  # NOT resolved
    task = await w.one("SELECT kind, title FROM ar_tasks")
    assert task.kind == "einvoice_rejected" and "Fix credit note" in task.title
    assert await w.rows("SELECT id FROM outbound_messages") == []


async def test_another_tenant_sees_none_of_it(world: World) -> None:
    w = world
    d = await w.dispute(claimed="2400.00", action="full_credit", amount="2400.00")
    async with client(w.app) as c:
        assert (await c.post(f"/api/v1/disputes/{d}/approve", headers=w.auth("priya"))).is_success
    async with tenant_transaction(w.sessions, uuid.uuid4()) as s:
        for table in ("credit_notes", "outbound_messages", "disputes"):
            assert (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0  # noqa: S608
