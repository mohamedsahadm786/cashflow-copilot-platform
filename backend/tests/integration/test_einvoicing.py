"""E-invoicing against Postgres (phase 4.3): our invoice as PINT AE → the mock ASP → its
signed MLS webhooks into the real API → the effects.

- RE: the submission rejected with the ASP's reason, **one** AR task, audit, outbox
  `einvoice.rejected`, the invoice's collection case paused (`einvoice_rejected`), the relay
  wakes the case; the invoice itself untouched.
- A resubmission AP: accepted, outbox `einvoice.accepted`, the rejection task closed, the
  case resumes, and the invoice is **not** paid (AP ≠ payment).
- The same webhook again: 200 `duplicate`, counted, nothing applied twice. Out of order
  (AP before AB): the late AB is kept as `stale`.
- Refused: a bad signature, a stale timestamp (injected clock), another tenant's connection,
  an unknown connection, an oversized body. A signed webhook naming another tenant's
  document changes nothing there. RLS on the three new tables.

No model is called (no recording needed). "Today" for the collection case is injected.
"""

from __future__ import annotations

import datetime as dt
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.collections import case as cases
from cashflow.collections.relay import CollectionsRelay
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind, Role
from cashflow.db.models.integrations import Connection
from cashflow.einvoice import service, signing
from cashflow.einvoice.mls import build_mls_xml
from cashflow.einvoice.mock_asp import MockAsp, MockAspProvider, Outcome, webhook_body
from cashflow.einvoice.provider import webhook_secrets
from cashflow.einvoice.run import (
    SubmitResult,
    ensure_connection,
    rotate_secret,
    seller_from_corpus,
    submit_with_mock,
)
from cashflow.events.bus import Event
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import find_asp_connection
from tests.integration.helpers import bearer, client, drop_tenant, migrate_test_db, running_app

pytestmark = pytest.mark.integration

TABLES = (
    "einvoice_status_events",
    "einvoice_webhook_receipts",
    "einvoice_submissions",
    "collection_drafts",
    "outbound_messages",
    "collection_cases",
    "event_deliveries",
    "inbox",
    "outbox",
    "ar_tasks",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "connections",
    "users",
)
INVOICE = "INV-2026-0076"  # Al Noor Medical Supplies, AED 24,085.00, due 16 Oct 2026
TODAY = dt.date(2026, 11, 15)
IBAN = "AE070330000110123456001"
REASON = "Buyer TRN does not match the FTA register"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@dataclass
class World:
    app: FastAPI
    tenant_id: uuid.UUID
    asp_id: uuid.UUID
    invoice_id: uuid.UUID

    @property
    def sessions(self) -> Any:
        return self.app.state.sessionmaker

    @property
    def kms(self) -> Any:
        return kms_from_settings(self.app.state.settings)

    async def rows(self, sql: str, tenant: uuid.UUID | None = None, **params: object) -> list[Any]:
        async with tenant_transaction(self.sessions, tenant or self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def one(self, sql: str, **params: object) -> Any:
        rows = await self.rows(sql, None, **params)
        assert len(rows) == 1, rows
        return rows[0]

    async def submit(self, outcome: Outcome) -> SubmitResult:
        async with client(self.app) as api:
            return await submit_with_mock(
                self.sessions,
                self.kms,
                self.tenant_id,
                self.asp_id,
                INVOICE,
                outcome=outcome,
                api=api,
            )

    async def secrets(self) -> list[str]:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            conn = await s.get(Connection, self.asp_id)
            assert conn is not None
            return webhook_secrets(self.kms, conn)


async def _tenant(app: FastAPI, slug: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    tid = uuid.uuid4()
    kms = kms_from_settings(app.state.settings)
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :n)"),
            {"i": tid, "s": f"{slug}-{tid.hex[:8]}", "n": "Rimalcrest Distribution LLC"},
        )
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
    await run_erp_sync(app.state.sessionmaker, tid, erp.id, FakeErpConnector())
    trn, name = seller_from_corpus()
    asp = await ensure_connection(
        app.state.sessionmaker, kms, tid, seller_trn=trn, seller_name=name
    )
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        inv = (
            await s.execute(text("SELECT id FROM invoices WHERE number = :n"), {"n": INVOICE})
        ).scalar_one()
    return tid, asp, inv


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        tid, asp, inv = await _tenant(app, "einv")
        yield World(app, tid, asp, inv)
        await drop_tenant(app, tid, TABLES)


# ================================================================== RE, then AP
async def test_a_rejection_opens_one_task_and_pauses_the_case(world: World) -> None:
    w = world
    await cases.open_cases(w.sessions, w.tenant_id, TODAY)
    done = await w.submit(Outcome.reject(REASON))
    assert done.webhook_codes == [200, 200] and done.status == "rejected"
    sub = await w.one(
        "SELECT status, mls_code, reason_code, reason_text, task_id FROM einvoice_submissions"
    )
    assert (sub.status, sub.mls_code, sub.reason_code, sub.reason_text) == (
        "rejected",
        "RE",
        "BV",
        REASON,
    )
    task = await w.one("SELECT id, kind, title, status, invoice_id FROM ar_tasks")
    assert task.id == sub.task_id and task.kind == "einvoice_rejected" and task.status == "open"
    assert task.title == f"E-invoice rejected: {REASON} — fix and resend {INVOICE}"
    assert task.invoice_id == w.invoice_id
    events = await w.rows(
        "SELECT event_type, payload FROM outbox WHERE event_type LIKE 'einvoice.%'"
    )
    assert sorted(e.event_type for e in events) == ["einvoice.rejected", "einvoice.submitted"]
    verdicts = await w.rows(
        "SELECT mls_code, verdict FROM einvoice_status_events ORDER BY received_at, id"
    )
    assert [tuple(v) for v in verdicts] == [("AB", "applied"), ("RE", "applied")]
    actions = {a.action for a in await w.rows("SELECT action FROM audit_log")}
    assert {"einvoice.submitted", "einvoice.received", "einvoice.rejected"} <= actions
    # The collection case pauses; the invoice itself is untouched.
    decision = await cases.evaluate(w.sessions, w.tenant_id, w.invoice_id, TODAY)
    assert decision.kind == "wait" and decision.reason == "einvoice_rejected"
    case = await w.one(
        "SELECT status, paused_reason FROM collection_cases WHERE invoice_id = :i", i=w.invoice_id
    )
    assert tuple(case) == ("paused", "einvoice_rejected")
    inv = await w.one("SELECT status, open_amount FROM invoices WHERE id = :i", i=w.invoice_id)
    assert inv.status == "open" and str(inv.open_amount) == "24085.00"


async def test_a_resubmission_accepted_resumes_the_case_and_is_not_a_payment(world: World) -> None:
    w = world
    await cases.open_cases(w.sessions, w.tenant_id, TODAY)
    await w.submit(Outcome.reject(REASON))
    await cases.evaluate(w.sessions, w.tenant_id, w.invoice_id, TODAY)
    done = await w.submit(Outcome.accept())
    assert done.webhook_codes == [200, 200] and done.status == "accepted"
    subs = await w.rows("SELECT status FROM einvoice_submissions ORDER BY created_at, id")
    assert [s.status for s in subs] == ["rejected", "accepted"]
    assert (await w.one("SELECT status FROM ar_tasks")).status == "done"  # the rejection's task
    accepted = await w.rows("SELECT payload FROM outbox WHERE event_type = 'einvoice.accepted'")
    assert len(accepted) == 1 and accepted[0].payload["invoice_number"] == INVOICE
    decision = await cases.evaluate(w.sessions, w.tenant_id, w.invoice_id, TODAY)
    assert decision.reason != "einvoice_rejected"
    case = await w.one(
        "SELECT status, paused_reason FROM collection_cases WHERE invoice_id = :i", i=w.invoice_id
    )
    assert case.paused_reason != "einvoice_rejected"
    inv = await w.one("SELECT status, open_amount FROM invoices WHERE id = :i", i=w.invoice_id)
    assert inv.status == "open" and str(inv.open_amount) == "24085.00"  # AP is NOT paid
    async with client(w.app) as c:
        uid = uuid.uuid4()
        async with tenant_transaction(w.sessions, w.tenant_id) as s:
            await s.execute(
                text(
                    "INSERT INTO users (id, tenant_id, email, display_name, role)"
                    " VALUES (:i, :t, 'priya@example.ae', 'priya', 'analyst')"
                ),
                {"i": uid, "t": w.tenant_id},
            )
        r = await c.get(
            "/api/v1/invoices?limit=200", headers=bearer(w.app, uid, w.tenant_id, Role.ANALYST)
        )
    row = next(i for i in r.json()["items"] if i["number"] == INVOICE)
    assert (row["einvoice_status"], row["einvoice_reason"], row["status"]) == (
        "accepted",
        None,
        "open",
    )


async def test_a_live_submission_blocks_another(world: World) -> None:
    w = world
    await w.submit(Outcome(("AB",)))  # received, not decided
    with pytest.raises(service.SubmitRefused, match="already has a live e-invoice"):
        await w.submit(Outcome.accept())


async def test_the_relay_wakes_the_case_on_einvoice_events(world: World) -> None:
    w = world
    sent: list[tuple[str, str]] = []

    class Handle:
        def __init__(self, wf: str) -> None:
            self.wf = wf

        async def signal(self, name: str, arg: Any, rpc_timeout: Any = None) -> None:
            sent.append((self.wf, name))

    class Fake:
        def get_workflow_handle(self, wf: str) -> Handle:
            return Handle(wf)

    relay = CollectionsRelay(Fake(), today=lambda: TODAY)  # type: ignore[arg-type]
    async with tenant_transaction(w.sessions, w.tenant_id) as s:
        for kind in ("einvoice.rejected", "einvoice.accepted"):
            await relay.handle(
                s, Event(uuid.uuid4(), w.tenant_id, kind, {"invoice_id": str(w.invoice_id)}, 1)
            )
    wf = f"{w.tenant_id}:collection:{w.invoice_id}"
    assert sent == [(wf, "case_changed"), (wf, "case_changed")]


# ================================================================== once, and out of order
async def test_the_same_webhook_twice_is_applied_once(world: World) -> None:
    w = world
    async with client(w.app) as api:
        asp = MockAsp(
            webhook_url=f"https://testserver/webhooks/einvoice/{w.asp_id}",
            secrets=await w.secrets(),
            http=api,
            outcome=Outcome.reject(REASON),
        )
        async with tenant_transaction(w.sessions, w.tenant_id) as s:
            prepared = await service.prepare(s, INVOICE, await s.get(Connection, w.asp_id))  # type: ignore[arg-type]
        provider = MockAspProvider(asp)
        doc = await provider.submit(prepared.xml, document_number=INVOICE)
        await provider.aclose()
        async with tenant_transaction(w.sessions, w.tenant_id) as s:
            await service.record_submission(
                s, w.tenant_id, connection_id=w.asp_id, prepared=prepared, document_id=doc
            )
        items = list(asp.queue)
        assert [await asp.send(i) for i in items] == [200, 200]
        again = await api.post(
            asp.webhook_url,
            content=items[1].body,
            headers={"content-type": "application/json"}
            | signing.headers(asp.secrets, items[1].webhook_id, int(time.time()), items[1].body),
        )
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    receipt = await w.one(
        "SELECT replays FROM einvoice_webhook_receipts WHERE webhook_id = :i", i=items[1].webhook_id
    )
    assert receipt.replays == 1
    assert len(await w.rows("SELECT id FROM ar_tasks")) == 1
    assert len(await w.rows("SELECT id FROM einvoice_status_events")) == 2
    assert len(await w.rows("SELECT id FROM outbox WHERE event_type = 'einvoice.rejected'")) == 1
    assert "einvoice.webhook_replayed" in {
        a.action for a in await w.rows("SELECT action FROM audit_log")
    }


async def test_ap_before_ab_keeps_accepted_and_records_the_late_ab(world: World) -> None:
    w = world
    done = await w.submit(Outcome(("AP", "AB")))
    assert done.status == "accepted"
    verdicts = await w.rows(
        "SELECT mls_code, verdict FROM einvoice_status_events ORDER BY received_at, id"
    )
    assert [tuple(v) for v in verdicts] == [("AP", "applied"), ("AB", "stale")]


# ================================================================== refusals
async def _post(w: World, url: str, body: bytes, hdrs: dict[str, str]) -> Any:
    async with client(w.app) as api:
        return await api.post(
            url, content=body, headers={"content-type": "application/json"} | hdrs
        )


async def test_a_bad_signature_or_a_stale_timestamp_is_401_and_audited(world: World) -> None:
    w = world
    url = f"/webhooks/einvoice/{w.asp_id}"
    body = b'{"type":"einvoice.mls","data":{}}'
    wrong = "whsec_" + "A" * 43 + "="
    r = await _post(w, url, body, signing.headers([wrong], "msg_x", int(time.time()), body))
    assert r.status_code == 401 and "signature" not in r.text.lower()
    secrets = await w.secrets()
    w.app.state.now = lambda: time.time() + signing.TOLERANCE_S + 1  # our clock, 5 min + 1 s on
    try:
        r = await _post(w, url, body, signing.headers(secrets, "msg_y", int(time.time()), body))
    finally:
        del w.app.state.now
    assert r.status_code == 401
    refused = await w.rows(
        "SELECT details FROM audit_log WHERE action = 'einvoice.webhook_refused'"
    )
    assert len(refused) == 2
    assert all(set(a.details) == {"bytes", "check"} for a in refused)  # sizes only, no body
    assert await w.rows("SELECT webhook_id FROM einvoice_webhook_receipts") == []


async def test_unknown_connection_oversized_and_unusable_bodies(world: World) -> None:
    w = world
    body = b"{}"
    r = await _post(w, f"/webhooks/einvoice/{uuid.uuid4()}", body, {})
    assert r.status_code == 401
    big = b"x" * (512 * 1024 + 1)
    r = await _post(w, f"/webhooks/einvoice/{w.asp_id}", big, {})
    assert r.status_code == 413
    secrets = await w.secrets()
    r = await _post(
        w,
        f"/webhooks/einvoice/{w.asp_id}",
        body,
        signing.headers(secrets, "m1", int(time.time()), body),
    )
    assert r.status_code == 400


async def test_rotation_both_secrets_verify(world: World) -> None:
    w = world
    old = await w.secrets()
    assert await rotate_secret(w.sessions, w.kms, w.tenant_id) == 2
    new = await w.secrets()
    assert new[1] == old[0] and new[0] != old[0]
    body = b"{}"
    for secret in new:  # either secret passes the signature (then the body is unusable: 400)
        r = await _post(
            w,
            f"/webhooks/einvoice/{w.asp_id}",
            body,
            signing.headers([secret], uuid.uuid4().hex, int(time.time()), body),
        )
        assert r.status_code == 400


async def test_another_tenant_can_neither_sign_for_nor_reach_this_one(world: World) -> None:
    w = world
    other, other_asp, _ = await _tenant(w.app, "einv-b")
    try:
        await w.submit(Outcome(("AB",)))
        doc = (await w.one("SELECT document_id FROM einvoice_submissions")).document_id
        mine = await w.secrets()
        # Our secret on the other tenant's URL: refused (each connection has its own secret).
        body = b"{}"
        r = await _post(
            w,
            f"/webhooks/einvoice/{other_asp}",
            body,
            signing.headers(mine, "m2", int(time.time()), body),
        )
        assert r.status_code == 401
        # The other tenant, correctly signed, naming OUR document: 404 there, ours untouched.
        async with tenant_transaction(w.sessions, other) as s:
            theirs = webhook_secrets(w.kms, await s.get(Connection, other_asp))  # type: ignore[arg-type]
        mls = build_mls_xml(
            mls_id="X",
            issue_date=TODAY,
            code="RE",
            document_ref=doc,
            reason_code="BV",
            reason_text="x",
        )
        body = webhook_body(doc, mls, dt.datetime.now(dt.UTC))
        r = await _post(
            w,
            f"/webhooks/einvoice/{other_asp}",
            body,
            signing.headers(theirs, "m3", int(time.time()), body),
        )
        assert r.status_code == 404
        assert (await w.one("SELECT status FROM einvoice_submissions")).status == "received"
        # RLS: neither tenant sees the other's rows in the new tables.
        for table in (
            "einvoice_submissions",
            "einvoice_status_events",
            "einvoice_webhook_receipts",
        ):
            assert await w.rows(f"SELECT 1 FROM {table}", tenant=other) == []  # noqa: S608
        async with tenant_transaction(w.sessions, uuid.uuid4()) as s:
            for table in (
                "einvoice_submissions",
                "einvoice_status_events",
                "einvoice_webhook_receipts",
            ):
                assert (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0  # noqa: S608
    finally:
        await drop_tenant(w.app, other, TABLES)


async def test_the_lookup_is_narrow_hardened_and_finds_only_active_asp_connections(
    world: World,
) -> None:
    w = world
    async with w.sessions() as s, s.begin():
        fn = (
            await s.execute(
                text(
                    "SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner) AS owner,"
                    " pg_get_function_result(p.oid) AS result"
                    " FROM pg_proc p WHERE p.proname = 'einvoice_find_connection'"
                )
            )
        ).one()
    assert fn.prosecdef and fn.owner == "cashflow_lookup"
    assert fn.proconfig == ["search_path=pg_catalog, public"]
    assert fn.result == "TABLE(tenant_id uuid, connection_id uuid)"
    found = await find_asp_connection(w.sessions, w.asp_id)
    assert found is not None and found.tenant_id == w.tenant_id
    erp = (await w.one("SELECT id FROM connections WHERE kind = 'odoo'")).id
    assert await find_asp_connection(w.sessions, erp) is None  # not an ASP connection
    await w.rows(
        "UPDATE connections SET status = 'disabled' WHERE id = :i RETURNING id", None, i=w.asp_id
    )
    assert await find_asp_connection(w.sessions, w.asp_id) is None  # disabled
