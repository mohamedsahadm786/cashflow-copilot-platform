"""The `erp-writer` consumer against Postgres, with the corpus ERP in memory (BUILD_GUIDE 2.3d).

The world of the matching tests (corpus ERP synced, 13 bank files loaded), matched: the rules
auto-apply the exact payments, each writes `ar.payment.applied`. Then:
1. the ERP is down → every delivery is retried later (attempt 1, error kept), nothing lost;
2. the ERP is back, but one invoice was paid in the ERP meanwhile → that payment becomes a
   `manual_action` task for a controller; every other payment is registered in the ERP;
3. the events are delivered again → nothing is registered twice.

And against the **real Odoo** (`make erp-up`, `make test-odoo`): one AED 1.00 payment lands
on an open invoice; delivered again with our inbox emptied (so only Odoo's own ref check is
left), there is still one payment. AED 1.00 keeps the invoice open, so the test can be rerun.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.bankfiles.ingest import ingest_bank_file
from cashflow.config import REPO_ROOT
from cashflow.connectors.base import ErpConnector, TransientConnectorError
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.odoo import OdooConnector
from cashflow.db.enums import ActorType, InvoiceStatus
from cashflow.events.bus import consume_once, dispatch_once
from cashflow.events.erp_writer import ErpWriter, connection_opener
from cashflow.events.outbox import add_event
from cashflow.matching.service import match_new_lines
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import open_erp_connector
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    drop_tenant,
    migrate_test_db,
    register_corpus_accounts,
    running_app,
)
from tests.integration.test_cash_matching import TABLES, World, _build
from tests.integration.test_erp_sync import _env, _tenant_with_connection

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        w = await _build(app)
        yield w
        await drop_tenant(app, w.tenant_id, ("event_deliveries", "inbox", *TABLES))


async def drain(w: World | FastAPI, writer: ErpWriter) -> None:
    sessions = (w.app if isinstance(w, World) else w).state.sessionmaker
    while await dispatch_once(sessions):
        pass
    while await consume_once(sessions, writer):
        pass


async def rows(w: World, sql: str) -> list[Any]:
    async with w.tx() as s:
        return list((await s.execute(text(sql))).all())


async def test_payments_reach_the_erp_once_and_a_refusal_becomes_a_task(world: World) -> None:
    w = world
    await match_new_lines(w.app.state.sessionmaker, w.tenant_id)
    events = await rows(
        w,
        "SELECT o.id, o.payload->>'invoice_number' AS number, i.erp_id FROM outbox o"
        " JOIN invoices i ON i.id = (o.payload->>'invoice_id')::uuid"
        " WHERE o.event_type = 'ar.payment.applied' ORDER BY o.occurred_at",
    )
    assert len(events) >= 12  # the exact payments the rules applied on their own

    # 1. The ERP is down: every delivery is kept for a retry.
    async def down(s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector:
        raise TransientConnectorError("odoo: connection refused")

    await drain(w, ErpWriter(down))
    waiting = await rows(
        w, "SELECT status, attempts, last_error FROM event_deliveries WHERE consumer = 'erp-writer'"
    )
    assert {(r.status, r.attempts) for r in waiting} == {("pending", 1)}
    assert len(waiting) == len(events)
    assert "connection refused" in waiting[0].last_error
    async with w.tx() as s:
        await s.execute(text("UPDATE event_deliveries SET next_attempt_at = now()"))

    # 2. Back up; one invoice was paid in the ERP meanwhile (someone booked it there by hand).
    erp = FakeErpConnector()
    paid_elsewhere = events[0]
    inv = erp.invoices[paid_elsewhere.erp_id]
    erp.invoices[inv.erp_id] = dataclasses.replace(
        inv, open_amount=inv.open_amount * 0, status=InvoiceStatus.PAID
    )

    async def up(s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector:
        return erp

    writer = ErpWriter(up)
    await drain(w, writer)
    done = await rows(w, "SELECT status FROM event_deliveries WHERE consumer = 'erp-writer'")
    assert {r.status for r in done} == {"done"}
    registered = await rows(
        w, "SELECT details FROM audit_log WHERE action = 'erp.payment_registered'"
    )
    assert len(registered) == len(events) - 1
    assert all(r.details["created"] for r in registered)
    for e in events[1:]:  # each one is in the ERP, under our event id
        assert str(e.id) in erp._payments
    tasks = await rows(w, "SELECT kind, title, details FROM ar_tasks WHERE kind = 'manual_action'")
    assert len(tasks) == 1
    assert paid_elsewhere.number in tasks[0].title
    assert "not open for payment" in tasks[0].details["erp_said"]

    # 3. Delivered again (e.g. the outbox replayed): the inbox stops it; nothing doubles.
    before = dict(erp._payments)
    async with w.tx() as s:
        await s.execute(
            text(
                "UPDATE event_deliveries SET status = 'pending', next_attempt_at = now()"
                " WHERE consumer = 'erp-writer'"
            )
        )
    await drain(w, writer)
    again = await rows(
        w, "SELECT status, attempts FROM event_deliveries WHERE consumer = 'erp-writer'"
    )
    assert {(r.status, r.attempts) for r in again} == {("done", 3)}  # really delivered again
    assert erp._payments == before


@pytest.mark.odoo
@pytest.mark.skipif(not _env("ODOO_TEST_API_KEY"), reason="make odoo-init-test")
async def test_a_payment_lands_in_the_real_odoo_once() -> None:
    async with running_app() as app:
        config = {"url": _env("ODOO_URL") or "http://localhost:8069", "database": "rimalcrest_test"}
        st = await _tenant_with_connection(app, config, _env("ODOO_TEST_API_KEY"))
        kms = kms_from_settings(app.state.settings)

        async def odoo() -> OdooConnector:
            async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
                erp = await open_erp_connector(s, kms, st.connection_id)
            assert isinstance(erp, OdooConnector)
            return erp

        try:
            erp = await odoo()
            try:
                await st.sync(erp)
            finally:
                await erp.aclose()
            await register_corpus_accounts(app, st.tenant_id)
            statement = REPO_ROOT / "corpus" / "bank_statements" / "statement_2026-11-05.mt940"
            await ingest_bank_file(
                app.state.sessionmaker,
                MemoryObjectStore(),
                tenant_id=st.tenant_id,
                file_name=statement.name,
                data=statement.read_bytes(),
                actor_type=ActorType.SYSTEM,
                actor_id=None,
            )
            async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
                inv = (
                    await s.execute(
                        text(
                            "SELECT id, number FROM invoices WHERE status IN"
                            " ('open', 'partially_paid') AND open_amount >= 1"
                            " ORDER BY number LIMIT 1"
                        )
                    )
                ).one()
                line_id = (
                    (await s.execute(text("SELECT id FROM bank_lines WHERE direction = 'credit'")))
                    .scalars()
                    .first()
                )
                event_id = await add_event(
                    s,
                    tenant_id=st.tenant_id,
                    event_type="ar.payment.applied",
                    aggregate_type="invoice",
                    aggregate_id=inv.id,
                    payload={
                        "proposal_id": str(uuid.uuid4()),
                        "method": "manual",
                        "approved_by": None,
                        "bank_line_id": str(line_id),
                        "invoice_id": str(inv.id),
                        "invoice_number": inv.number,
                        "amount": "1.00",
                        "currency": "AED",
                        "value_date": dt.date(2026, 11, 5).isoformat(),
                    },
                )
            writer = ErpWriter(connection_opener(kms, allow_fake=False))
            await drain(app, writer)

            async def payments() -> list[Any]:
                erp = await odoo()
                try:
                    return await erp._odoo.search_read(
                        "account.payment", [["memo", "=", str(event_id)]], ["id", "amount"]
                    )
                finally:
                    await erp.aclose()

            first = await payments()
            assert [p["amount"] for p in first] == [1.0]
            # Again, with our inbox emptied: only Odoo's own ref check stands in the way.
            async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
                await s.execute(text("DELETE FROM inbox"))
                await s.execute(
                    text(
                        "UPDATE event_deliveries SET status = 'pending', next_attempt_at = now()"
                        " WHERE consumer = 'erp-writer'"
                    )
                )
            await drain(app, writer)
            assert await payments() == first
            async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
                created = (
                    (
                        await s.execute(
                            text(
                                "SELECT details->>'created' FROM audit_log"
                                " WHERE action = 'erp.payment_registered' ORDER BY seq"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert created == ["true", "false"]
        finally:
            await drop_tenant(app, st.tenant_id, ("event_deliveries", "inbox", *TABLES))
