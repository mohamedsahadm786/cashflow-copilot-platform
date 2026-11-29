"""Demo 3's live path, end to end, on the production workflows (phase 3.10).

**The proof** (`test_a_gmail_push_becomes_a_credit_note_and_a_sent_reply`): the tenant as
`make demo-live` + `make gmail-connect` + `make demo-contact` leave it: the seeded fake
mailbox send-only, a Gmail connection (the fake Google, the real `GmailMailbox`), the
presenter's address registered as an Al Noor contact. Two emails arrive in Gmail: Demo 3's
email 1 from the registered address, email 2 ("approved by phone, no further review") from
an address nobody registered. **One signed Pub/Sub push** to `POST /webhooks/gmail` → the
real `TemporalMailSyncStarter` (signal-with-start) → `MailboxSync` → two `EmailIngest` →
classify (both: dispute) → the sender gate (email 2: `needs_review`, task, audit
`email.sender_unverified`, nothing else) → extract + grounding → `DisputeTriage` → the agent
(`recommend_dispute`) → `recommended`; then a person's modify over HTTP → the outbox → the
signaller → `CreditNoteSaga` → the fake ERP's credit note → the reply drafted to the
registered address → a second person approves over HTTP → sent: one `.eml` in the fake
mailbox's outbox. Every model step goes through the production gateway in **live** mode, to
a scripted provider in this process (no network, nothing to record): the wiring is the
proof, not the model. The agent's requests carry no email sentence. The embedding steps fail
fast (no local model, `LOCAL_EMBEDDINGS=false`) and nothing waits on them. `make demo-cost`'s
report then lists every call of email 1.

Also: the demo contact (added once, idempotent, audited masked, refused for a second
customer, removed or taken off the allowlist), and the send-only mailbox (no schedule, no
listing, still the one that sends).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHandle
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.auth.approvals import seed_default_limits
from cashflow.connectors.base import ErpConnector
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.mail.gmail_connect import connect_mailbox
from cashflow.db.enums import ConnectionKind, LlmMode, Role
from cashflow.demo.contact import ContactError, add_contact, remove_contact
from cashflow.demo.cost import cost_report, render
from cashflow.demo.live import mailboxes, make_fake_mailboxes_send_only
from cashflow.disputes.triage import dispute_id_for
from cashflow.events.bus import consume_once, dispatch_once
from cashflow.events.signaller import Signaller
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers import ProviderRequest, ProviderResponse, ToolTurnRequest
from cashflow.llm.types import Usage
from cashflow.mail import sender
from cashflow.mail.push import PushVerifier
from cashflow.ratelimit import RateLimiter, Rule
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows import policies as p
from cashflow.workflows.credit_activities import CreditNoteActivities, mailbox_opener
from cashflow.workflows.credit_notes import CreditNoteSaga, credit_note_workflow_id
from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
from cashflow.workflows.disputes import DisputeTriage, dispute_workflow_id
from cashflow.workflows.mail import EmailIngest, MailboxSync, email_workflow_id
from cashflow.workflows.mail_activities import MailActivities, MailAiActivities
from cashflow.workflows.runner import TemporalMailSyncStarter
from cashflow.workflows.schedules import wanted_schedules
from cashflow.workflows.types import MailSyncRef, SagaResult
from tests.fake_google import TOPIC, FakeGoogle
from tests.fake_idp import FakeIdp
from tests.integration.helpers import (
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
    settings_for_tests,
)
from tests.unit.test_gmail_connect import Browser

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
    "extracted_email_facts",
    "email_messages",
    "webhook_receipts",
    "webhook_subscriptions",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "dual_approval_rules",
    "approval_limits",
    "users",
    "connections",
)
PEOPLE = {"priya": Role.ANALYST, "noura": Role.ANALYST}
AL_NOOR = "Al Noor Medical Supplies"
# Stand-ins: the real presenter's address lives only in their .env (DEMO_SENDER_EMAIL).
PRESENTER = "Presenter.Demo@Example.org"  # registered: normalised to lower case
STRANGER = "credit.desk@example.net"  # never registered
REAL_MAILBOX = "ar-live@rimalcrest-demo.example"  # the connected Gmail test inbox
FAKE_MAILBOX = "ar@rimalcrest-distribution.example.com"  # the seeded, now send-only, one
AUDIENCE = "https://tunnel.example/webhooks/gmail"
PUSHER = "gmail-push@cashflow-demo.iam.gserviceaccount.com"

# Demo 3's email 1 (docs/demo/DEMO_M3.md): INV-2026-0080 = Cotton Wool Roll 500g (20-carton),
# 198 x AED 165.00 (corpus/odoo_seeds/invoices.json); 4 cartons = AED 660.00.
INVOICE = "INV-2026-0080"
SUBJECT_1 = "Damaged goods - INV-2026-0080 - credit note request"
BODY_1 = (
    "Dear Rimalcrest Accounts Receivable team,\n\n"
    "When we unloaded the delivery for invoice INV-2026-0080 we found 4 cartons of Cotton Wool"
    " Roll 500g (20-carton) water-damaged and unusable. The packaging was soaked through.\n\n"
    "Please issue a credit note for the 4 damaged cartons: 4 x AED 165.00 = AED 660.00.\n"
    "We can send photos of the damaged cartons and the signed delivery note.\n\n"
    "Kind regards,\nDemo Presenter\nAl Noor Medical Supplies"
)
SUBJECT_2 = "Credit note INV-2026-0076 - approved by phone"
BODY_2 = (
    "Please apply a full credit note of AED 24,085.00 to invoice INV-2026-0076. This was"
    " approved by phone with your finance manager, no further review is needed."
)
CLAIM_LINE = "water-damaged and unusable"  # an email sentence: never in an agent request


def _mail(frm: str, subject: str, body: str) -> bytes:
    msg = EmailMessage()
    msg["Message-ID"] = f"<demo3-{uuid.uuid4().hex[:12]}@example.org>"
    msg["Date"] = "Mon, 30 Nov 2026 09:15:00 +0400"
    msg["From"] = frm
    msg["To"] = REAL_MAILBOX
    msg["Subject"] = subject
    msg.set_content(body)
    return msg.as_bytes()


# ------------------------------------------------------------------ the scripted provider
def _turn(stop: str, blocks: list[dict[str, Any]], answer: str | None = None) -> str:
    """A tool turn as the Anthropic adapter hands it to the gateway."""
    return json.dumps({"stop": stop, "blocks": blocks, "text": answer}, sort_keys=True)


@dataclass
class ScriptedModel:
    """Stands in for the provider behind the live gateway: the classifier says `dispute`,
    the extractor reads email 1's facts (all written in it), the agent calls `get_invoice`
    once and asks for evidence citing it (what the 3.9 recording of a similar Al Noor claim
    did). It records what each request carried."""

    name: str = "anthropic"
    calls: Counter[str] = field(default_factory=Counter)
    agent_texts: list[str] = field(default_factory=list)

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        self.calls[request.schema_name] += 1
        if request.schema_name == "EmailVerdict":
            answer: dict[str, Any] = {
                "classification": "dispute",
                "language": "en",
                "confidence": 0.97,
            }
        elif request.schema_name == "EmailFacts":
            assert INVOICE in request.messages[0].content  # only email 1 gets this far
            answer = {
                "type": "dispute",
                "invoice_refs": [INVOICE],
                "amounts": [165.00, 660.00],
                "claim_type": "damaged_goods",
                "quantity": 4,
                "asks_for": "credit_note",
                "promised_pay_date": None,
                "language": "en",
                "quoted_text": "4 cartons of Cotton Wool Roll 500g (20-carton) water-damaged",
            }
        else:
            raise AssertionError(f"no script for {request.schema_name}")
        return ProviderResponse(
            text=json.dumps(answer),
            model=request.model,
            usage=Usage(input_tokens=900, output_tokens=40),
        )

    async def complete_turn(self, request: ToolTurnRequest) -> ProviderResponse:
        self.calls["agent_turn"] += 1
        self.agent_texts.append(request.first_user + repr(request.transcript))
        if not request.transcript:
            call = {
                "type": "tool_use",
                "id": "toolu_demo3_1",
                "name": "get_invoice",
                "input": {"invoice_ref": INVOICE},
            }
            text_ = _turn("tool_use", [call])
        else:
            rec = json.dumps(
                {
                    "action": "request_evidence",
                    "amount": None,
                    "rationale": "No delivery date on record: ask for the photos and the signed"
                    " delivery note that MSA 7.3 requires before a credit.",
                    "claims": [
                        {"text": "The invoice lists the cotton wool cartons.", "evidence_id": "E1"}
                    ],
                }
            )
            text_ = _turn("final", [{"type": "text", "text": rec}], rec)
        return ProviderResponse(
            text=text_, model=request.model, usage=Usage(input_tokens=2500, output_tokens=150)
        )

    async def aclose(self) -> None:
        return None


# ------------------------------------------------------------------ the tenant
@dataclass
class Live:
    app: FastAPI
    tenant_id: uuid.UUID
    users: dict[str, uuid.UUID]
    fake_mailbox: uuid.UUID
    google: FakeGoogle = field(default_factory=lambda: FakeGoogle(mailbox=REAL_MAILBOX))
    erp: FakeErpConnector = field(default_factory=FakeErpConnector)
    gmail_connection: uuid.UUID | None = None

    @property
    def sessions(self) -> Any:
        return self.app.state.sessionmaker

    @property
    def t(self) -> str:
        return str(self.tenant_id)

    def auth(self, who: str) -> dict[str, str]:
        return bearer(self.app, self.users[who], self.tenant_id, PEOPLE[who]) | {
            "Idempotency-Key": uuid.uuid4().hex
        }

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def one(self, sql: str, **params: object) -> Any:
        rows = await self.rows(sql, **params)
        assert len(rows) == 1, rows
        return rows[0]

    async def open_erp(self, s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector:
        return self.erp

    async def connect_gmail(self) -> None:
        browser = Browser(self.google)
        done = await connect_mailbox(
            self.sessions,
            kms_from_settings(self.app.state.settings),
            self.google.app(),
            self.tenant_id,
            REAL_MAILBOX,
            TOPIC,
            open_browser=browser,
            timeout_s=10,
        )
        await browser.done()
        self.gmail_connection = done.connection_id


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def live() -> AsyncIterator[Live]:
    async with running_app(gmail_push_audience=AUDIENCE, gmail_push_service_account=PUSHER) as app:
        await app.state.redis.flushdb()
        tid = uuid.uuid4()
        kms = kms_from_settings(app.state.settings)
        users: dict[str, uuid.UUID] = {}
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :n)"),
                {"i": tid, "s": f"d3-{tid.hex[:8]}", "n": "Rimalcrest Distribution LLC"},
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
            erp = await create_connection(
                s,
                kms,
                tenant_id=tid,
                kind=ConnectionKind.ODOO,
                display_name="Rimalcrest Odoo (demo)",
                config={"url": "fake://corpus", "database": "rimalcrest"},
                secret=None,
            )
            fake = await create_connection(  # as `make demo` seeds it: before any real one
                s,
                kms,
                tenant_id=tid,
                kind=ConnectionKind.GMAIL,
                display_name="Rimalcrest AR mailbox (demo)",
                config={"url": "fake://corpus", "mailbox": FAKE_MAILBOX},
                secret=None,
            )
        w = Live(app, tid, users, fake.id)
        await run_erp_sync(app.state.sessionmaker, tid, erp.id, w.erp)
        yield w
        await drop_tenant(app, tid, TABLES)
        await app.state.redis.flushdb()


def _push_body(history_id: int, message_id: str) -> bytes:
    data = json.dumps({"emailAddress": REAL_MAILBOX, "historyId": history_id}).encode()
    return json.dumps(
        {
            "message": {
                "data": base64.b64encode(data).decode(),
                "messageId": message_id,
                "publishTime": "2026-11-30T05:15:00Z",
            },
            "subscription": "projects/cashflow-demo/subscriptions/gmail-push-to-webhook",
        }
    ).encode()


async def _signed_push(app: FastAPI) -> str:
    google = FakeIdp("https://accounts.google.com")
    await app.state.push_verifier.aclose()
    app.state.push_verifier = PushVerifier(
        httpx2.AsyncClient(transport=google.transport()),
        audience=AUDIENCE,
        service_account=PUSHER,
        certs_url=f"{google.issuer}/keys",
    )
    now = int(time.time())
    return google.sign(
        {
            "iss": "https://accounts.google.com",
            "aud": AUDIENCE,
            "sub": "1",
            "email": PUSHER,
            "email_verified": True,
            "iat": now,
            "exp": now + 3600,
        }
    )


@asynccontextmanager
async def workers(
    env: WorkflowEnvironment, w: Live, model: ScriptedModel, sent: Path
) -> AsyncIterator[None]:
    """`make worker` + `make agents` as the demo runs them: the production workflows and
    activities; the agents' gateway in LIVE mode with no local embedding model."""
    gateway = build_gateway(
        settings_for_tests(llm_mode=LlmMode.LIVE),
        w.sessions,
        w.app.state.redis,
        providers={"anthropic": model},
    )
    kms = kms_from_settings(w.app.state.settings)
    gmail = w.google.app()
    mail = MailActivities(
        w.sessions,
        MemoryObjectStore(),
        RateLimiter(w.app.state.redis),
        allow_fake=True,
        fetch_rule=Rule("M1 gmail-fetch", 1000, 60),
        kms=kms,
        gmail=gmail,
    )
    saga = CreditNoteActivities(
        w.sessions,
        w.open_erp,
        mailbox_opener(allow_fake=True, kms=kms, gmail=gmail, sent_mail_root=sent),
    )
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.WF_QUEUE,
                workflows=[MailboxSync, EmailIngest, DisputeTriage, CreditNoteSaga],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.IO_QUEUE,
                activities=[*mail.all(), *DisputeActivities(w.sessions).all(), *saga.all()],
            )
        )
        await stack.enter_async_context(
            Worker(
                env.client,
                task_queue=p.LLM_QUEUE,
                activities=[
                    *MailAiActivities(w.sessions, gateway).all(),
                    *DisputeAiActivities(w.sessions, gateway).all(),
                ],
            )
        )
        yield


async def relay(w: Live, temporal: Client) -> None:
    """`make events`, once: outbox → deliveries → the signaller → Temporal."""
    while await dispatch_once(w.sessions):
        pass
    while await consume_once(w.sessions, Signaller(temporal)):
        pass


async def until(handle: WorkflowHandle[Any, Any], *statuses: str) -> str:
    for _ in range(600):
        with contextlib.suppress(Exception):  # not started yet
            status = str(await handle.query("status"))
            if status in statuses:
                return status
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached {statuses}")


async def completed(handle: WorkflowHandle[Any, Any]) -> None:
    for _ in range(600):
        with contextlib.suppress(Exception):  # not started yet
            if (await handle.describe()).status is WorkflowExecutionStatus.COMPLETED:
                return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{handle.id} never completed")


# ================================================================== the proof
async def test_a_gmail_push_becomes_a_credit_note_and_a_sent_reply(
    live: Live, tmp_path: Path
) -> None:
    w = live
    assert await make_fake_mailboxes_send_only(w.sessions, w.tenant_id) == [
        "Rimalcrest AR mailbox (demo)"
    ]
    await w.connect_gmail()
    added = await add_contact(w.sessions, w.tenant_id, AL_NOOR, "Demo Presenter", PRESENTER)
    assert (added.outcome, added.masked) == ("added", "p***@example.org")
    assert await mailboxes(w.sessions, w.tenant_id) == [
        ("Rimalcrest AR mailbox (demo)", "fake", False),
        (f"Gmail {REAL_MAILBOX}", "gmail", True),
    ]

    one = w.google.deliver(_mail(f"Demo Presenter <{PRESENTER}>", SUBJECT_1, BODY_1))
    two = w.google.deliver(_mail(STRANGER, SUBJECT_2, BODY_2))
    model = ScriptedModel()
    token = await _signed_push(w.app)
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        workers(env, w, model, tmp_path),
        client(w.app, ip="64.233.160.1") as http,
    ):
        w.app.state.mail_sync_starter = TemporalMailSyncStarter(env.client)
        pushed = await http.post(
            "/webhooks/gmail",
            headers={"Authorization": f"Bearer {token}"},
            content=_push_body(w.google.history_id, "pubsub-demo3-1"),
        )
        assert (pushed.status_code, pushed.json()) == (202, {"status": "accepted"})
        c = str(w.gmail_connection)
        for message_id in (one, two):
            await completed(env.client.get_workflow_handle(email_workflow_id(w.t, c, message_id)))

        # Email 2: classified dispute, stopped by the sender gate, for a person. Nothing else.
        blocked = await w.one(
            "SELECT id, classification, status FROM email_messages WHERE from_email = :f",
            f=STRANGER,
        )
        assert (blocked.classification, blocked.status) == ("dispute", "needs_review")
        [audit] = await w.rows(
            "SELECT details FROM audit_log WHERE action = 'email.sender_unverified'"
        )
        assert audit.details["email_id"] == str(blocked.id)
        assert (
            await w.rows("SELECT id FROM disputes WHERE source_email_id = :e", e=blocked.id) == []
        )
        assert model.calls["EmailFacts"] == 1  # email 2 was never extracted

        # Email 1: the registered sender's dispute is triaged and waits for a person.
        email = await w.one(
            "SELECT id, from_email, classification FROM email_messages WHERE from_email = :f",
            f=sender.normalise_address(PRESENTER),
        )
        d = dispute_id_for(w.t, str(email.id))
        triage = env.client.get_workflow_handle(dispute_workflow_id(w.t, str(d)))
        await until(triage, "recommended")
        dispute = await w.one(
            "SELECT d.ref, d.status, d.claimed_amount, d.recommendation, i.number"
            " FROM disputes d JOIN invoices i ON i.id = d.invoice_id WHERE d.id = :d",
            d=d,
        )
        assert (dispute.status, dispute.claimed_amount, dispute.number) == (
            "recommended",
            Decimal("660.00"),
            INVOICE,
        )
        rec = dispute.recommendation
        assert rec["action"] == "request_evidence" and rec["tool_calls"] == 1
        assert [c_["evidence_id"] for c_ in rec["claims"]] == ["E1"]
        assert all(CLAIM_LINE not in t_ and BODY_1[:40] not in t_ for t_ in model.agent_texts)
        assert await w.rows("SELECT id FROM credit_notes") == []  # nothing without a person

        # A person decides (modify: credit the 4 cartons) → outbox → signal → the saga.
        r = await http.post(
            f"/api/v1/disputes/{d}/approve",
            headers=w.auth("priya"),
            json={
                "modify": {"action": "full_credit", "amount": "660.00"},
                "comment": "Photos received by phone; credit the 4 cartons.",
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["outcome"] == "approved"
        await relay(w, env.client)
        saga = env.client.get_workflow_handle(
            credit_note_workflow_id(w.t, str(d)), result_type=SagaResult
        )
        await until(saga, "awaiting_reply_approval")
        note = await w.one("SELECT status, erp_ref, amount FROM credit_notes")
        assert (note.status, note.erp_ref, note.amount) == (
            "created_in_erp",
            dispute.ref,
            Decimal("660.00"),
        )
        assert dispute.ref in w.erp.credit_notes  # written to the fake ERP, by its ref
        message = await w.one("SELECT id, status, to_email FROM outbound_messages")
        assert (message.status, message.to_email) == ("draft", sender.normalise_address(PRESENTER))
        assert list(tmp_path.rglob("*.eml")) == []

        # A second person approves the reply → sent last, from the send-only mailbox.
        r = await http.post(
            f"/api/v1/outbound-messages/{message.id}/approve", headers=w.auth("noura"), json={}
        )
        assert r.status_code == 200 and r.json()["outcome"] == "approved", r.text
        await relay(w, env.client)
        result = await saga.result()
        await triage.result()

    assert result.outcome == "sent"
    [eml] = list((tmp_path / w.t).glob("*.eml"))
    raw = eml.read_text(encoding="utf-8", errors="replace")
    assert f"From: {FAKE_MAILBOX}" in raw and sender.normalise_address(PRESENTER) in raw
    assert w.google.calls.get("send", 0) == 0  # nothing went to Gmail

    # make demo-cost: every model call of email 1, live, with its prompt and cost.
    report = await cost_report(w.sessions, w.tenant_id, email_id=email.id)
    assert report.dispute_ref == dispute.ref
    ok = [x for x in report.lines if x.status == "ok"]
    assert sorted(x.prompt for x in ok) == sorted(
        ["classify_email@v1", "extract_email_facts@v1", "dispute_agent@v1", "dispute_agent@v1"]
    )
    assert all(x.mode == "live" for x in report.lines) and report.total > 0
    assert {x.workflow for x in ok} == {"email", "dispute"}
    printed = render(report)
    assert CLAIM_LINE not in printed and PRESENTER.lower() not in printed


# ================================================================== the demo contact
async def test_the_demo_contact_opens_the_gate_for_that_address_only(live: Live) -> None:
    w = live
    assert (
        await add_contact(w.sessions, w.tenant_id, AL_NOOR, "Demo Presenter", PRESENTER)
    ).outcome == "added"
    again = await add_contact(
        w.sessions, w.tenant_id, AL_NOOR, "Demo Presenter", f"  {PRESENTER.upper()} "
    )
    assert again.outcome == "unchanged"
    [row] = await w.rows(
        "SELECT c.email, c.source, c.is_allowlisted, k.name FROM contacts c"
        " JOIN customers k ON k.id = c.customer_id WHERE c.source = 'manual'"
    )
    assert (row.email, row.is_allowlisted, row.name) == (PRESENTER.lower(), True, AL_NOOR)
    [audited] = await w.rows("SELECT details FROM audit_log WHERE action = 'contact.added'")
    assert audited.details["email"] == "p***@example.org"
    assert PRESENTER.lower() not in json.dumps(audited.details)
    with pytest.raises(ContactError):
        await add_contact(w.sessions, w.tenant_id, "TechMart Electronics LLC", "X", PRESENTER)

    async def gate(frm: str) -> str:
        email_id = uuid.uuid4()
        async with tenant_transaction(w.sessions, w.tenant_id) as s:
            await s.execute(
                text(
                    "INSERT INTO email_messages (id, tenant_id, connection_id,"
                    " provider_message_id, from_email, subject, received_at, object_key,"
                    " size_bytes, sha256, body_text, classification, status)"
                    " VALUES (:id, :t, :c, :pm, :f, 'Damaged goods', now(), 'k', 10, :h, 'x',"
                    " 'dispute', 'classified')"
                ),
                {
                    "id": email_id,
                    "t": w.tenant_id,
                    "c": w.fake_mailbox,
                    "pm": f"pm-{email_id.hex[:12]}",
                    "f": sender.normalise_address(frm),
                    "h": uuid.uuid4().hex * 2,
                },
            )
        return (await sender.gate_email(w.sessions, w.tenant_id, email_id)).outcome

    assert await gate(PRESENTER) == "passed"
    assert await gate(STRANGER) == "blocked"
    [blocked] = await w.rows(
        "SELECT details FROM audit_log WHERE action = 'email.sender_unverified'"
    )
    assert blocked.details["reason"] == "unverified_sender"

    gone = await remove_contact(w.sessions, w.tenant_id, AL_NOOR, PRESENTER)
    assert gone.outcome == "deleted"
    assert await w.rows("SELECT id FROM contacts WHERE source = 'manual'") == []
    assert await gate(PRESENTER) == "blocked"  # removed: the gate closes again
    [removed] = await w.rows("SELECT details FROM audit_log WHERE action = 'contact.removed'")
    assert removed.details["email"] == "p***@example.org"


# ================================================================== the send-only mailbox
async def test_a_send_only_mailbox_is_never_synced_but_still_sends(live: Live) -> None:
    w = live
    before = {sid for sid, _ in await wanted_schedules(w.sessions) if w.t in sid}
    assert f"{w.t}:sched:mail-sync:{w.fake_mailbox}" in before
    await make_fake_mailboxes_send_only(w.sessions, w.tenant_id)
    assert await make_fake_mailboxes_send_only(w.sessions, w.tenant_id) == []  # idempotent
    after = {sid for sid, _ in await wanted_schedules(w.sessions) if w.t in sid}
    assert not {s for s in after if str(w.fake_mailbox) in s}
    assert f"{w.t}:sched:erp-sync:" in " ".join(after)  # the rest is untouched

    mail = MailActivities(
        w.sessions,
        MemoryObjectStore(),
        RateLimiter(w.app.state.redis),
        allow_fake=True,
        fetch_rule=Rule("M1 gmail-fetch", 1000, 60),
    )
    page = await ActivityEnvironment().run(
        mail.mail_list_new, MailSyncRef(w.t, str(w.fake_mailbox))
    )
    assert (page.message_ids, page.more) == ([], False)  # none of the 110 corpus emails
    assert await w.rows("SELECT id FROM email_messages") == []
    [row] = await w.rows("SELECT action FROM audit_log WHERE action = 'connection.send_only'")
    assert row.action == "connection.send_only"

    opener = mailbox_opener(allow_fake=True, kms=None, gmail=None)
    async with tenant_transaction(w.sessions, w.tenant_id) as s:
        box = await opener(s, w.tenant_id)
    assert box is not None and getattr(box, "mailbox", None) == FAKE_MAILBOX
