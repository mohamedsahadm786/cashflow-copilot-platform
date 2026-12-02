"""Collections against Postgres (phase 4.1): the case's state machine, the draft, the
approvals (a final notice needs a controller; an editor can't approve their own edit), the
send last through the guarded path, the pauses (no contact, a dispute, a sales hold, a
promise to pay), the stop and the skip, the settings, the relay's signals and RLS.

The model is never called here: a fake gateway answers (the eval suite
`evals/collections` holds the real recordings), so no recording is needed. "Today" is passed
in everywhere (Al Noor INV-2026-0076, AED 24,085.00, due 16 Oct 2026: 30 days overdue on
15 Nov 2026 = the final notice).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.auth.approvals import seed_default_limits
from cashflow.collections import case as cases
from cashflow.collections.relay import CollectionsRelay
from cashflow.connectors.fake import FakeErpConnector
from cashflow.crm.holds import HoldInfo
from cashflow.db.enums import ConnectionKind, LlmCallStatus, LlmMode, ResidencyTier, Role
from cashflow.events.bus import Event
from cashflow.llm.schemas import ReminderDraft
from cashflow.llm.types import GatewayResult, ProviderUnavailable, Usage
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.credit_activities import mailbox_opener
from tests.integration.helpers import (
    bearer,
    client,
    drop_tenant,
    migrate_test_db,
    running_app,
)

pytestmark = pytest.mark.integration

TABLES = (
    "collection_drafts",
    "outbound_messages",
    "collection_cases",
    "extracted_email_facts",
    "disputes",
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
    "approval_limits",
    "users",
    "connections",
)
PEOPLE = {"priya": Role.ANALYST, "omar": Role.CONTROLLER, "sara": Role.CONTROLLER}
INVOICE = "INV-2026-0076"
TODAY = dt.date(2026, 11, 15)  # 30 days after the due date: the final notice
IBAN = "AE070330000110123456001"
BILLING = "maryam.haddad@alnoormedical.example.com"
SENDER = "aisha.khoury@alnoormedical.example.com"  # an allowlisted Al Noor ERP contact


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


def good_body() -> str:
    return (
        "Dear Maryam Haddad,\n\nThis is our final notice for invoice INV-2026-0076, due on 16"
        " October 2026. AED 24,085.00 is still outstanding. Please pay by bank transfer to IBAN"
        f" {IBAN}, quoting INV-2026-0076, or contact us to agree a payment date. If we don't hear"
        " from you, a member of our team will contact you to discuss it. If there is a"
        " problem with the invoice, please tell us.\n\nAccounts Receivable\n"
        "Rimalcrest Distribution LLC"
    )


class FakeGateway:
    """The drafting model, answered in code (no recording, no network)."""

    def __init__(self, body: str | None = None, down: bool = False) -> None:
        self.body, self.down, self.calls = body or good_body(), down, 0

    async def complete(self, **kw: Any) -> GatewayResult[ReminderDraft]:
        self.calls += 1
        if self.down:
            raise ProviderUnavailable("no provider")
        draft = ReminderDraft(language="en", subject="Final notice: INV-2026-0076", body=self.body)
        return GatewayResult(
            draft,
            "anthropic",
            "claude-sonnet-5-5",
            Usage(900, 300),
            Decimal("0.0048"),
            LlmCallStatus.OK,
            LlmMode.REPLAY,
            ResidencyTier.GLOBAL,
        )


@dataclass
class World:
    app: FastAPI
    tenant_id: uuid.UUID
    users: dict[str, uuid.UUID]
    mail_connection: uuid.UUID
    invoice_id: uuid.UUID
    customer_id: uuid.UUID

    @property
    def sessions(self) -> Any:
        return self.app.state.sessionmaker

    def auth(self, who: str) -> dict[str, str]:
        headers = bearer(self.app, self.users[who], self.tenant_id, PEOPLE[who])
        return headers | {"Idempotency-Key": uuid.uuid4().hex}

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

    async def add_billing_contact(self) -> None:
        await self.exec(
            "INSERT INTO contacts (tenant_id, customer_id, name, email, role, source)"
            " VALUES (:t, :c, 'Maryam Haddad', :e, 'billing', 'manual')",
            t=self.tenant_id,
            c=self.customer_id,
            e=BILLING,
        )

    async def evaluate(self, today: dt.date = TODAY) -> cases.Decision:
        return await cases.evaluate(self.sessions, self.tenant_id, self.invoice_id, today)

    async def draft(self, step: int = 3, gw: FakeGateway | None = None) -> cases.DraftDone:
        return await cases.draft_step(
            self.sessions,
            gw or FakeGateway(),  # type: ignore[arg-type]
            self.tenant_id,
            self.invoice_id,
            step,
            TODAY,
        )

    async def case(self) -> Any:
        return await self.one(
            "SELECT id, status, step, paused_reason, outcome, next_action_on, last_sent_at,"
            " promised_until FROM collection_cases WHERE invoice_id = :i",
            i=self.invoice_id,
        )

    async def events(self, kind: str) -> list[Any]:
        return await self.rows("SELECT payload FROM outbox WHERE event_type = :k", k=kind)


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        tid = uuid.uuid4()
        users: dict[str, uuid.UUID] = {}
        kms = kms_from_settings(app.state.settings)
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :n)"),
                {"i": tid, "s": f"col-{tid.hex[:8]}", "n": "Rimalcrest Distribution LLC"},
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
            await s.execute(
                text("INSERT INTO tenant_bank_accounts (tenant_id, iban) VALUES (:t, :i)"),
                {"t": tid, "i": IBAN},
            )
            erp = await create_connection(
                s,
                kms,
                tenant_id=tid,
                kind=ConnectionKind.ODOO,
                display_name="ERP",
                config={"url": "fake://corpus"},
                secret=None,
            )
            mail = await create_connection(
                s,
                kms,
                tenant_id=tid,
                kind=ConnectionKind.GMAIL,
                display_name="AR mailbox",
                config={
                    "url": "fake://corpus",
                    "mailbox": "ar@rimalcrest-distribution.example.com",
                },
                secret=None,
            )
        await run_erp_sync(app.state.sessionmaker, tid, erp.id, FakeErpConnector())
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            inv = (
                await s.execute(
                    text("SELECT id, customer_id FROM invoices WHERE number = :n"), {"n": INVOICE}
                )
            ).one()
        w = World(app, tid, users, mail.id, inv.id, inv.customer_id)
        yield w
        await drop_tenant(app, tid, TABLES)


async def _open(w: World) -> None:
    invoices = await cases.open_cases(w.sessions, w.tenant_id, TODAY)
    assert str(w.invoice_id) in invoices


# ================================================================== the scan
async def test_the_scan_opens_one_case_per_overdue_invoice_and_never_a_second(world: World) -> None:
    w = world
    first = await cases.open_cases(w.sessions, w.tenant_id, TODAY)
    again = await cases.open_cases(w.sessions, w.tenant_id, TODAY)
    assert first == again and str(w.invoice_id) in first
    overdue = await w.one(
        "SELECT count(*) AS n FROM invoices WHERE status IN ('open', 'partially_paid')"
        " AND due_date <= :d",
        d=TODAY - dt.timedelta(days=1),
    )
    assert len(first) == overdue.n  # every overdue open invoice, derived, never hard-coded
    row = await w.case()
    assert row.status == "active" and row.step is None
    wf = await w.one("SELECT workflow_id FROM collection_cases WHERE id = :i", i=row.id)
    assert wf.workflow_id == f"{w.tenant_id}:collection:{w.invoice_id}"


# ================================================================== no contact → a task
async def test_no_allowlisted_ar_contact_means_no_draft_and_one_task(world: World) -> None:
    w = world
    await _open(w)
    d = await w.evaluate()
    assert (d.kind, d.reason) == ("wait", "no_allowlisted_contact")
    await w.evaluate()  # again: still one task, one pause event
    tasks = await w.rows("SELECT details FROM ar_tasks WHERE status = 'open'")
    assert [t.details["reason"] for t in tasks] == ["collection_no_contact"]
    assert len(await w.events("collection.case_paused")) == 1
    assert await w.rows("SELECT id FROM outbound_messages") == []
    # A person adds the customer's billing contact: the case resumes and drafts.
    await w.add_billing_contact()
    d = await w.evaluate()
    assert (d.kind, d.step) == ("draft", 3)
    assert len(await w.events("collection.case_resumed")) == 1
    assert await w.rows("SELECT id FROM ar_tasks WHERE status = 'open'") == []


# ================================================================== the whole path
async def test_final_notice_needs_a_controller_then_it_is_sent_last(
    world: World, tmp_path: Path
) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    assert (await w.evaluate()).kind == "draft"
    done = await w.draft()
    assert (done.outcome, done.source) == ("drafted", "model")
    assert (await w.draft()).outcome == "unchanged"  # a retried draft writes nothing new
    msg = await w.one(
        "SELECT id, status, required_role, to_email, template, collection_case_id"
        " FROM outbound_messages"
    )
    assert (msg.status, msg.required_role, msg.to_email) == ("draft", "controller", BILLING)
    assert msg.template == "collection_reminder@v2"
    d = await w.evaluate()
    assert (d.kind, d.message_id) == ("await_decision", str(msg.id))
    assert (await w.case()).status == "waiting_approval"

    async with client(w.app) as c:
        detail = (
            await c.get(f"/api/v1/collections/{msg.collection_case_id}", headers=w.auth("priya"))
        ).json()
        assert detail["drafts"][0]["message"]["approve_blocked_reason"].startswith(
            "A final notice needs a controller"
        )
        r = await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("priya"))
        assert r.json()["type"] == "https://cashflow.ae/errors/final-notice-needs-controller"
        r = await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("omar"))
        assert r.status_code == 200, r.text
    d = await w.evaluate()
    assert (d.kind, d.message_id) == ("send", str(msg.id))
    opener = mailbox_opener(allow_fake=True, kms=None, gmail=None, sent_mail_root=tmp_path)
    sent = await cases.send_step(w.sessions, w.tenant_id, w.invoice_id, msg.id, opener, TODAY)
    assert sent.outcome == "sent"
    assert len(list(tmp_path.rglob("*.eml"))) == 1
    row = await w.case()
    assert (row.status, row.step) == ("active", 3) and row.last_sent_at is not None
    for kind in ("reminder_drafted", "reminder_approved", "reminder_sent"):
        assert len(await w.events(f"collection.{kind}")) == 1, kind
    # The next step is the call, at +45: a timer until 30 Nov, then a controller task.
    d = await w.evaluate()
    assert (d.kind, d.wait_days, d.step) == ("wait", 15, 4)
    d = await w.evaluate(dt.date(2026, 11, 30))
    assert (d.kind, d.reason) == ("done", "call_customer")
    row = await w.case()
    assert (row.status, row.outcome, row.step) == ("stopped", "call_customer", 4)
    task = await w.one("SELECT assignee_role, details FROM ar_tasks WHERE status = 'open'")
    assert (task.assignee_role, task.details["reason"]) == (
        "controller",
        "collection_call_customer",
    )


async def test_an_editor_cannot_approve_their_own_edit(world: World) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    await w.draft()
    msg = await w.one("SELECT id FROM outbound_messages")
    async with client(w.app) as c:
        r = await c.post(
            f"/api/v1/outbound-messages/{msg.id}",
            headers=w.auth("omar"),
            json={"subject": "Final notice: INV-2026-0076", "body": good_body() + "\nThank you."},
        )
        assert r.status_code == 200, r.text
        r = await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("omar"))
        assert r.json()["type"] == "https://cashflow.ae/errors/maker-checker"
        r = await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("sara"))
        assert r.status_code == 200, r.text


async def test_an_edit_that_breaks_a_check_cant_be_approved_and_the_diff_is_shown(
    world: World,
) -> None:
    """Demo 4 finding 4: the walkthrough's accidental edit doubled a sentence; another edit
    changes the amount. The approver sees the text as drafted next to the edit, the issues,
    and the API refuses the approval until a clean edit."""
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    await w.draft()
    msg = await w.one("SELECT id, collection_case_id FROM outbound_messages")
    doubled = good_body().replace(
        "please tell us.", "please tell us. If there is a problem with the invoice, please tell us."
    )
    async with client(w.app) as c:

        async def edit(body: str) -> None:
            r = await c.post(
                f"/api/v1/outbound-messages/{msg.id}",
                headers=w.auth("omar"),
                json={"subject": "Final notice: INV-2026-0076", "body": body},
            )
            assert r.status_code == 200, r.text

        await edit(doubled)
        detail = (
            await c.get(f"/api/v1/collections/{msg.collection_case_id}", headers=w.auth("sara"))
        ).json()
        m = detail["drafts"][0]["message"]
        assert (m["original_body"], m["body"]) == (good_body(), doubled)
        assert [i["code"] for i in m["edit_issues"]] == ["repeated_text"]
        assert m["approve_blocked_reason"].startswith("The edited text fails the code checks")
        r = await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("sara"))
        assert r.status_code == 422, r.text
        assert r.json()["type"] == "https://cashflow.ae/errors/edit-fails-checks"

        await edit(good_body().replace("AED 24,085.00", "AED 20,000.00"))
        m = (await c.get(f"/api/v1/outbound-messages/{msg.id}", headers=w.auth("sara"))).json()
        codes = {i["code"] for i in m["edit_issues"]}
        assert {"amount_not_in_facts", "missing_amount"} <= codes
        assert m["original_body"] == good_body()  # the first edit's "before" is kept

        await edit(good_body() + "\nThank you.")  # a clean edit
        m = (await c.get(f"/api/v1/outbound-messages/{msg.id}", headers=w.auth("sara"))).json()
        assert (m["edit_issues"], m["approve_blocked_reason"]) == ([], None)
        r = await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("sara"))
        assert r.status_code == 200, r.text


async def test_an_analyst_sees_reject_refused_on_a_final_notice(world: World) -> None:
    """Demo 4 finding 3: the API refuses an analyst's Reject on a final notice (403); the
    screen gets the same sentence to grey the button out."""
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    await w.draft()
    msg = await w.one("SELECT id, collection_case_id FROM outbound_messages")
    async with client(w.app) as c:
        mine = (
            await c.get(f"/api/v1/collections/{msg.collection_case_id}", headers=w.auth("priya"))
        ).json()["drafts"][0]["message"]
        theirs = (
            await c.get(f"/api/v1/collections/{msg.collection_case_id}", headers=w.auth("omar"))
        ).json()["drafts"][0]["message"]
        refused = await c.post(
            f"/api/v1/outbound-messages/{msg.id}/reject", headers=w.auth("priya")
        )
    assert mine["reject_blocked_reason"].startswith("A final notice needs a controller")
    assert theirs["reject_blocked_reason"] is None
    assert refused.status_code == 403
    assert refused.json()["type"] == "https://cashflow.ae/errors/final-notice-needs-controller"


async def test_the_case_page_says_as_of_which_day_it_was_evaluated(world: World) -> None:
    """Demo 4 finding 6: `make collections-scan TODAY=2026-11-15` vs the real today."""
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate(TODAY)
    case_id = (await w.case()).id
    async with client(w.app) as c:
        detail = (await c.get(f"/api/v1/collections/{case_id}", headers=w.auth("priya"))).json()
    assert (detail["as_of"], detail["days_overdue_as_of"]) == (TODAY.isoformat(), 30)


async def test_a_draft_that_fails_a_check_is_replaced_by_the_template(world: World) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    bad = good_body().replace("AED 24,085.00", "AED 20,000.00 (a 5% discount)")
    done = await w.draft(gw=FakeGateway(bad))
    assert (done.source, done.fallback_reason) == ("template", "checks_failed")
    row = await w.one("SELECT source, fallback_reason, checks FROM collection_drafts")
    codes = {c["code"] for c in row.checks}
    assert {"amount_not_in_facts", "forbidden_discount"} <= codes
    body = await w.one("SELECT body, template FROM outbound_messages")
    assert "AED 24,085.00" in body.body and "discount" not in body.body
    assert body.template == "collection_template@v2"
    # A person rejects it: the step counts as handled, the call is next (on 30 Nov).
    await w.exec("UPDATE outbound_messages SET status = 'discarded'")
    assert (await w.evaluate()).kind == "wait"
    assert (await w.case()).step == 3


# ================================================================== pauses
async def _dispute(w: World, status: str = "open") -> uuid.UUID:
    did = uuid.uuid4()
    await w.exec(
        "INSERT INTO disputes (id, tenant_id, ref, customer_id, invoice_id, claim_type, status,"
        " opened_on) VALUES (:id, :t, 'D-2026-0901', :c, :i, 'damaged_goods', :s, :day)",
        id=did,
        t=w.tenant_id,
        c=w.customer_id,
        i=w.invoice_id,
        s=status,
        day=dt.date(2026, 11, 14),
    )
    return did


async def test_a_dispute_pauses_the_case_and_withdraws_the_draft_until_it_closes(
    world: World,
) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    await w.draft()
    did = await _dispute(w)
    d = await w.evaluate()
    assert (d.kind, d.reason) == ("wait", "dispute")
    row = await w.case()
    assert (row.status, row.paused_reason) == ("paused", "dispute")
    draft = await w.one(
        "SELECT d.status, m.status AS m FROM collection_drafts d"
        " JOIN outbound_messages m ON m.id = d.message_id"
    )
    assert (draft.status, draft.m) == ("withdrawn", "discarded")
    paused = await w.events("collection.case_paused")
    assert paused[0].payload["reason"] == "dispute"
    await w.exec(
        "UPDATE disputes SET status = 'closed_no_action', outcome = 'no_action',"
        " resolved_on = :d WHERE id = :i",
        d=TODAY,
        i=did,
    )
    d = await w.evaluate()
    assert (d.kind, d.step) == ("draft", 3)  # resumes at the step it was at
    assert len(await w.events("collection.case_resumed")) == 1
    assert (await w.draft()).outcome == "drafted"  # a new draft for the same step


async def test_a_sales_hold_pauses_before_drafting_and_before_sending(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    await w.draft()
    msg = await w.one("SELECT id FROM outbound_messages")
    async with client(w.app) as c:
        assert (
            await c.post(f"/api/v1/outbound-messages/{msg.id}/approve", headers=w.auth("omar"))
        ).is_success
    assert (await w.evaluate()).kind == "send"
    hold = HoldInfo(
        uuid.uuid4(),
        w.customer_id,
        "Big deal",
        Decimal("245000.00"),
        "AED",
        dt.date(2027, 1, 26),
        None,
        dt.datetime.now(dt.UTC),
    )

    async def on_hold(s: Any, tenant_id: uuid.UUID, customer_id: uuid.UUID) -> HoldInfo | None:
        return hold if customer_id == w.customer_id else None

    # The 4.0 hold rule has its own tests; here only its answer matters.
    monkeypatch.setattr(cases, "is_on_sales_hold", on_hold)
    opener = mailbox_opener(allow_fake=True, kms=None, gmail=None, sent_mail_root=tmp_path)
    sent = await cases.send_step(w.sessions, w.tenant_id, w.invoice_id, msg.id, opener, TODAY)
    assert (sent.outcome, sent.reason) == ("withdrawn", "sales_hold")
    assert list(tmp_path.rglob("*.eml")) == []
    d = await w.evaluate()
    assert (d.kind, d.reason) == ("wait", "sales_hold")
    assert (await w.draft()).outcome == "not_due"  # checked before drafting too
    monkeypatch.setattr(cases, "is_on_sales_hold", lambda *a: _none())
    assert (await w.evaluate()).kind == "draft"


async def _none() -> None:
    return None


async def test_paid_in_full_closes_and_a_partial_payment_goes_on(world: World) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.exec(
        "UPDATE invoices SET open_amount = 4085.00, status = 'partially_paid' WHERE id = :i",
        i=w.invoice_id,
    )
    assert (await w.evaluate()).kind == "draft"
    await w.draft(gw=FakeGateway(down=True))  # the template, with the new open amount
    body = await w.one("SELECT body FROM outbound_messages")
    assert "AED 4,085.00" in body.body
    await w.exec(
        "UPDATE invoices SET open_amount = 0, status = 'paid' WHERE id = :i", i=w.invoice_id
    )
    d = await w.evaluate()
    assert (d.kind, d.reason) == ("done", "paid")
    row = await w.case()
    assert (row.status, row.outcome) == ("closed", "paid")
    assert (await w.one("SELECT status FROM collection_drafts")).status == "withdrawn"
    closed = await w.events("collection.case_closed")
    assert closed[0].payload["outcome"] == "paid"


async def _promise_email(w: World, body: str, promised: str | None) -> uuid.UUID:
    email_id = uuid.uuid4()
    await w.exec(
        "INSERT INTO email_messages (id, tenant_id, connection_id, provider_message_id,"
        " from_email, subject, received_at, object_key, size_bytes, sha256, body_text,"
        " language, classification, status) VALUES (:id, :t, :c, :pm, :f, :subj, now(), 'k',"
        " 10, :h, :b, 'en', 'promise_to_pay', 'extracted')",
        id=email_id,
        t=w.tenant_id,
        c=w.mail_connection,
        pm=f"pm-{email_id.hex[:12]}",
        f=SENDER,
        subj=f"Re: {INVOICE}",
        h=uuid.uuid4().hex * 2,
        b=body,
    )
    facts = {
        "type": "promise_to_pay",
        "invoice_refs": [INVOICE],
        "amounts": [],
        "claim_type": "none",
        "quantity": None,
        "asks_for": "none",
        "promised_pay_date": promised,
        "language": "en",
        "quoted_text": "",
    }
    await w.exec(
        "INSERT INTO extracted_email_facts (tenant_id, email_id, schema_version, facts,"
        " is_valid, extractor_model) VALUES (:t, :e, 1, CAST(:f AS jsonb), true, 'x')",
        t=w.tenant_id,
        e=email_id,
        f=json.dumps(facts),
    )
    return email_id


async def test_a_grounded_promise_pauses_until_the_date_plus_3_days(world: World) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    email = await _promise_email(w, "We will pay on 20 November 2026.", "2026-11-20")
    async with tenant_transaction(w.sessions, w.tenant_id) as s:
        done = await cases.record_promise(s, w.tenant_id, email, TODAY)
    assert (done.outcome, done.grounded, list(done.invoice_ids)) == (
        "recorded",
        True,
        [str(w.invoice_id)],
    )
    d = await w.evaluate()
    assert (d.kind, d.reason, d.wait_days) == ("wait", "promise_to_pay", 8)
    assert (await w.case()).promised_until == dt.date(2026, 11, 23)
    assert (await w.evaluate(dt.date(2026, 11, 24))).kind == "draft"


async def test_a_promise_without_its_date_in_the_email_pauses_7_days_with_a_task(
    world: World,
) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    email = await _promise_email(w, "We will pay next week.", "2026-11-21")
    async with tenant_transaction(w.sessions, w.tenant_id) as s:
        done = await cases.record_promise(s, w.tenant_id, email, TODAY)
    assert (done.outcome, done.grounded) == ("recorded", False)
    assert (await w.case()).promised_until == TODAY + dt.timedelta(days=7)
    task = await w.one("SELECT details FROM ar_tasks WHERE status = 'open'")
    assert task.details["reason"] == "collection_promise_unverified"


# ================================================================== a person's actions
async def test_stop_needs_a_comment_and_skip_moves_to_the_next_step(world: World) -> None:
    w = world
    await w.add_billing_contact()
    await _open(w)
    await w.evaluate()
    await w.draft()
    case_id = (await w.case()).id
    async with client(w.app) as c:
        r = await c.post(f"/api/v1/collections/{case_id}/skip", headers=w.auth("priya"), json={})
        assert r.status_code == 200, r.text
        assert r.json()["step"] == 3
        assert len(await w.events("collection.step_skipped")) == 1
        r = await c.post(
            f"/api/v1/collections/{case_id}/stop", headers=w.auth("priya"), json={"comment": ""}
        )
        assert r.status_code == 422
        r = await c.post(
            f"/api/v1/collections/{case_id}/stop",
            headers=w.auth("priya"),
            json={"comment": "Customer in administration: handled by legal team offline."},
        )
        assert r.status_code == 200, r.text
        assert (r.json()["status"], r.json()["outcome"]) == ("stopped", "stopped_by_person")
        r = await c.post(
            f"/api/v1/collections/{case_id}/stop", headers=w.auth("priya"), json={"comment": "x"}
        )
        assert r.status_code == 409
        listed = (await c.get("/api/v1/collections", headers=w.auth("priya"))).json()["items"]
        assert any(i["id"] == str(case_id) and i["status"] == "stopped" for i in listed)
        detail = (await c.get(f"/api/v1/collections/{case_id}", headers=w.auth("priya"))).json()
    actions = [t["action"] for t in detail["timeline"]]
    assert actions[0] == "collection_case.opened" and "collection_case.closed" in actions
    closed = await w.events("collection.case_closed")
    assert closed[0].payload["by"] == "person" and "comment" not in closed[0].payload
    assert (await w.evaluate()).kind == "done"


# ================================================================== the relay
class FakeTemporal:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def get_workflow_handle(self, workflow_id: str) -> Any:
        outer = self

        class Handle:
            async def signal(self, name: str, arg: Any, rpc_timeout: Any = None) -> None:
                outer.sent.append((workflow_id, name, arg.event_id))

        return Handle()


async def test_the_relay_wakes_the_invoices_case(world: World) -> None:
    w = world
    await _open(w)
    fake = FakeTemporal()
    relay = CollectionsRelay(fake, today=lambda: TODAY)  # type: ignore[arg-type]
    wf = f"{w.tenant_id}:collection:{w.invoice_id}"
    async with tenant_transaction(w.sessions, w.tenant_id) as s:
        e1 = uuid.uuid4()
        await relay.handle(
            s,
            Event(e1, w.tenant_id, "ar.payment.applied", {"invoice_id": str(w.invoice_id)}, 1),
        )
        e2 = uuid.uuid4()
        await relay.handle(
            s,
            Event(e2, w.tenant_id, "sales_hold.opened", {"customer_id": str(w.customer_id)}, 1),
        )
        e3 = uuid.uuid4()
        await relay.handle(  # a dispute's reply decision is not the case's
            s,
            Event(e3, w.tenant_id, "ar.outbound_message.decided", {"dispute_id": "x"}, 1),
        )
    assert fake.sent[0] == (wf, "payment_applied", str(e1))
    # A sales hold is the customer's: every running case of Al Noor is woken, 0076 among them.
    running = await w.rows(
        "SELECT invoice_id FROM collection_cases WHERE customer_id = :c", c=w.customer_id
    )
    holds = {x[0] for x in fake.sent if x[1] == "sales_hold"}
    assert wf in holds
    assert holds == {f"{w.tenant_id}:collection:{r.invoice_id}" for r in running}
    assert all(x[2] == str(e2) for x in fake.sent[1:])
    assert len(fake.sent) == 1 + len(running)  # nothing for the dispute's reply


# ================================================================== settings and tenancy
async def test_the_cadence_settings_are_validated_and_audited(world: World) -> None:
    w = world
    admin = uuid.uuid4()
    await w.exec(
        "INSERT INTO users (id, tenant_id, email, display_name, role)"
        " VALUES (:i, :t, 'admin@example.ae', 'admin', 'tenant_admin')",
        i=admin,
        t=w.tenant_id,
    )
    headers = bearer(w.app, admin, w.tenant_id, Role.TENANT_ADMIN)
    async with client(w.app) as c:
        got = (await c.get("/api/v1/settings/dunning", headers=headers)).json()
        assert got == {
            "friendly_day": 1,
            "firm_day": 15,
            "final_day": 30,
            "stop_day": 45,
            "pre_due": False,
        }
        bad = {"friendly_day": 1, "firm_day": 30, "final_day": 30, "stop_day": 45}
        assert (
            await c.put("/api/v1/settings/dunning", headers=headers, json=bad)
        ).status_code == 422
        bad = {"friendly_day": 1, "firm_day": 15, "final_day": 30, "stop_day": 121}
        assert (
            await c.put("/api/v1/settings/dunning", headers=headers, json=bad)
        ).status_code == 422
        new = {"friendly_day": 3, "firm_day": 14, "final_day": 28, "stop_day": 42, "pre_due": True}
        r = await c.put("/api/v1/settings/dunning", headers=headers, json=new)
        assert r.status_code == 200 and r.json() == new
        r = await c.put("/api/v1/settings/dunning", headers=w.auth("omar"), json=new)
        assert r.status_code == 403
    assert await w.rows("SELECT seq FROM audit_log WHERE action = 'dunning_settings.changed'")
    with pytest.raises(Exception, match="dunning_cadence"):
        await w.exec("UPDATE tenants SET dunning_firm_day = 50")


async def test_another_tenant_sees_no_case(world: World) -> None:
    w = world
    await _open(w)
    other = uuid.uuid4()
    async with tenant_transaction(w.sessions, other) as s:
        for table in ("collection_cases", "collection_drafts"):
            n = (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608
            assert n == 0, table
    async with client(w.app) as c:
        theirs = bearer(w.app, uuid.uuid4(), other, Role.ANALYST)
        case_id = (await w.case()).id
        assert (await c.get(f"/api/v1/collections/{case_id}", headers=theirs)).status_code in (
            401,
            404,
        )
