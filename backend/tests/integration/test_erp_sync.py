"""The ERP sync against Postgres (docs/BLUEPRINT.md 9, 15; BUILD_GUIDE 1.6b).

The phase's proof: 100 invoices synced; a second sync changes nothing and sends no events;
a real change syncs as exactly one update; a crash halfway is finished by the next run with
no duplicates. Runs against the corpus fake (CI) and, with `-m odoo`, the real Odoo 19.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import (
    CreditNoteDTO,
    CustomerDTO,
    ErpConnector,
    InvoiceDTO,
    PaymentDTO,
    PermanentConnectorError,
    TransientConnectorError,
)
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind
from cashflow.matching.clean import normalise_name
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection, open_erp_connector, read_secret
from cashflow.sync.erp import SyncError, run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app

pytestmark = pytest.mark.integration

TABLES = ("outbox", "invoice_lines", "invoices", "contacts", "customers", "connections")
INVOICES = json.loads((REPO_ROOT / "corpus/odoo_seeds/invoices.json").read_text(encoding="utf-8"))
LINES = sum(len(i["line_items"]) for i in INVOICES)


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Clock:
    def __init__(self) -> None:
        self.now = dt.datetime(2026, 11, 15, 8, 0, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.now


class Setup:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID, connection_id: uuid.UUID) -> None:
        self.app, self.tenant_id, self.connection_id = app, tenant_id, connection_id

    async def sync(self, erp: ErpConnector) -> Any:
        return await run_erp_sync(
            self.app.state.sessionmaker, self.tenant_id, self.connection_id, erp
        )

    async def count(self, sql: str, **params: object) -> int:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            return int((await s.execute(text(sql), params)).scalar_one())

    async def one(self, sql: str, **params: object) -> Any:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            return (await s.execute(text(sql), params)).one()


async def _tenant_with_connection(app: FastAPI, config: dict[str, Any], secret: str) -> Setup:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"sy-{tid.hex[:8]}"},
        )
        conn = await create_connection(
            s,
            kms_from_settings(app.state.settings),
            tenant_id=tid,
            kind=ConnectionKind.ODOO,
            display_name="Rimalcrest Odoo",
            config=config,
            secret=secret,
        )
    return Setup(app, tid, conn.id)


@pytest.fixture
async def setup() -> AsyncIterator[Setup]:
    async with running_app() as app:
        st = await _tenant_with_connection(app, {"url": "http://fake", "database": "x"}, "k")
        yield st
        await drop_tenant(app, st.tenant_id, TABLES)


# ================================================================== the proof
async def test_first_sync_then_nothing_changes(setup: Setup) -> None:
    erp = FakeErpConnector(clock=Clock())
    first = await setup.sync(erp)
    assert (first.customers_created, first.contacts_written) == (10, 25)
    assert (first.invoices_created, first.invoices_updated, first.events) == (100, 0, 100)
    assert await setup.count("SELECT count(*) FROM invoices") == 100
    assert await setup.count("SELECT count(*) FROM invoice_lines") == LINES
    assert await setup.count("SELECT count(*) FROM invoices WHERE status = 'paid'") == 9
    assert (
        await setup.count("SELECT count(*) FROM outbox WHERE event_type = 'ar.invoice.synced'")
        == 100
    )
    total = await setup.one("SELECT sum(total_amount) AS amount FROM invoices")
    assert total.amount == sum(Decimal(str(i["amount_aed"])) for i in INVOICES)

    second = await setup.sync(erp)  # the same data again
    assert second.changed == 0 and second.events == 0
    assert await setup.count("SELECT count(*) FROM outbox") == 100  # no new events
    assert await setup.count("SELECT count(*) FROM audit_log WHERE action = 'erp.synced'") == 1
    assert set(second.cursor) == {"customers", "invoices"}


async def test_one_real_change_is_one_update_and_one_event(setup: Setup) -> None:
    clock = Clock()
    erp = FakeErpConnector(clock=clock)
    await setup.sync(erp)
    target = next(i for i in erp.invoices.values() if i.number == "INV-2026-0003")
    clock.now += dt.timedelta(hours=1)
    await erp.register_payment(
        PaymentDTO(target.erp_id, Decimal("1000.00"), dt.date(2026, 11, 15), "x"), "ref-1"
    )

    report = await setup.sync(erp)
    assert (report.invoices_created, report.invoices_updated, report.events) == (0, 1, 1)
    row = await setup.one(
        "SELECT status, open_amount, total_amount FROM invoices WHERE number = 'INV-2026-0003'"
    )
    assert (row.status, row.open_amount) == ("partially_paid", row.total_amount - 1000)
    event = await setup.one("SELECT payload FROM outbox ORDER BY occurred_at DESC, id DESC LIMIT 1")
    assert event.payload["change"] == "updated" and event.payload["status"] == "partially_paid"
    assert report.cursor["invoices"] == clock.now.isoformat()


class CrashAfter:
    """The real fake, but the ERP connection drops after `n` invoices."""

    def __init__(self, inner: FakeErpConnector, n: int) -> None:
        self.inner, self.n = inner, n

    async def check(self) -> Any:
        return await self.inner.check()

    def fetch_customers(self, since: dt.datetime | None) -> AsyncIterator[CustomerDTO]:
        return self.inner.fetch_customers(since)

    async def fetch_invoices(self, since: dt.datetime | None) -> AsyncIterator[InvoiceDTO]:
        sent = 0
        async for inv in self.inner.fetch_invoices(since):
            if sent == self.n:
                raise TransientConnectorError("connection reset")
            sent += 1
            yield inv

    async def register_payment(self, payment: PaymentDTO, ref: str) -> Any:
        return await self.inner.register_payment(payment, ref)

    async def create_credit_note(self, credit: CreditNoteDTO, ref: str) -> Any:
        return await self.inner.create_credit_note(credit, ref)

    async def aclose(self) -> None:
        await self.inner.aclose()


async def test_crash_halfway_is_finished_by_the_next_run(setup: Setup) -> None:
    erp = FakeErpConnector(clock=Clock())
    with pytest.raises(TransientConnectorError):
        await setup.sync(CrashAfter(erp, 60))
    # The first batch of 50 was committed with its cursor; the open batch was rolled back.
    assert await setup.count("SELECT count(*) FROM invoices") == 50
    assert await setup.count("SELECT count(*) FROM outbox") == 50

    report = await setup.sync(erp)  # the retry
    assert report.invoices_created == 50  # only the missing ones
    assert await setup.count("SELECT count(*) FROM invoices") == 100
    assert await setup.count("SELECT count(*) FROM outbox") == 100  # no duplicate events
    assert await setup.count("SELECT count(DISTINCT erp_id) FROM invoices") == 100


async def test_permanent_errors_mark_the_connection(setup: Setup) -> None:
    class NoCustomers(CrashAfter):
        async def fetch_customers(self, since: dt.datetime | None) -> AsyncIterator[CustomerDTO]:
            for _ in ():
                yield _

    erp = FakeErpConnector(clock=Clock())
    with pytest.raises(SyncError, match="is not synced"):
        await setup.sync(NoCustomers(erp, 1000))
    row = await setup.one("SELECT status, last_error FROM connections")
    assert row.status == "error" and "is not synced" in row.last_error

    await setup.sync(erp)  # fixed: the next good run makes it active again
    row = await setup.one("SELECT status, last_error, last_synced_at FROM connections")
    assert (row.status, row.last_error) == ("active", None) and row.last_synced_at


async def test_mapped_fields(setup: Setup) -> None:
    await setup.sync(FakeErpConnector(clock=Clock()))
    c = await setup.one(
        "SELECT name, name_normalised, trn, payment_terms_days FROM customers"
        " WHERE name = 'TechMart Electronics LLC'"
    )
    assert (c.name_normalised, c.trn, c.payment_terms_days) == (
        "techmart electronics",
        "100000000000001",
        60,
    )
    roles = await setup.one(
        "SELECT count(*) FILTER (WHERE role = 'ap') AS ap, count(*) FILTER (WHERE source = 'erp'"
        " AND is_allowlisted) AS allowed FROM contacts"
    )
    assert roles.ap >= 1 and roles.allowed == 25


@pytest.mark.parametrize(
    ("name", "normalised"),
    [
        ("Al Noor Medical Supplies L.L.C.", "al noor medical supplies"),
        ("Nova Logistics FZE", "nova logistics"),
        ("Smith & Sons Trading Est.", "smith and sons"),  # "trading" is a legal word (8.1)
        ("Gulf Stars Trading Co.", "gulf stars"),
        ("LLC", "llc"),  # never empty
    ],
)
def test_normalise_name(name: str, normalised: str) -> None:
    assert normalise_name(name) == normalised


# ================================================================== secrets
async def test_secret_is_sealed_in_the_row(setup: Setup) -> None:
    async with running_app() as app:
        st = await _tenant_with_connection(
            app, {"url": "http://odoo", "database": "db"}, "a-very-secret-odoo-key"
        )
        try:
            row = await st.one(
                "SELECT secret_ciphertext, wrapped_data_key, kms_key_id FROM connections"
            )
            assert b"a-very-secret-odoo-key" not in bytes(row.secret_ciphertext)
            assert row.kms_key_id.startswith("local:")
            async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
                from cashflow.db.models.integrations import Connection

                conn = await s.get(Connection, st.connection_id)
                assert conn is not None
                kms = kms_from_settings(app.state.settings)
                assert read_secret(kms, conn) == "a-very-secret-odoo-key"
            # Another tenant can't even see it (forced RLS), so can't open it.
            async with tenant_transaction(app.state.sessionmaker, setup.tenant_id) as s:
                with pytest.raises(PermanentConnectorError, match="no connection"):
                    await open_erp_connector(s, kms, st.connection_id)
        finally:
            await drop_tenant(app, st.tenant_id, TABLES)


# ================================================================== the real Odoo
def _env(key: str) -> str:
    path = REPO_ROOT / ".env"
    m = (
        re.search(rf"^{key}=(.*)$", path.read_text(encoding="utf-8"), re.M)
        if path.exists()
        else None
    )
    return m.group(1).strip() if m else ""


@pytest.mark.odoo
@pytest.mark.skipif(not _env("ODOO_TEST_API_KEY"), reason="make odoo-init-test")
async def test_sync_from_the_real_odoo() -> None:
    async with running_app() as app:
        config = {"url": _env("ODOO_URL") or "http://localhost:8069", "database": "rimalcrest_test"}
        st = await _tenant_with_connection(app, config, _env("ODOO_TEST_API_KEY"))
        try:
            async with tenant_transaction(app.state.sessionmaker, st.tenant_id) as s:
                erp = await open_erp_connector(
                    s, kms_from_settings(app.state.settings), st.connection_id
                )
            try:
                first = await st.sync(erp)
                second = await st.sync(erp)
            finally:
                await erp.aclose()
            assert first.customers_created >= 10 and first.invoices_created >= 100
            assert first.contacts_written >= 25
            assert second.events == 0  # the same-second rows came again: all no-ops
            assert (
                await st.count("SELECT count(*) FROM invoices WHERE number LIKE 'INV-2026-%'")
                == 100
            )
        finally:
            await drop_tenant(app, st.tenant_id, TABLES)


async def test_a_value_appearing_from_null_is_a_change(setup: Setup) -> None:
    """Why IS DISTINCT FROM and not <>: NULL <> '1000…' is NULL, not true, so a TRN added
    in the ERP later would never sync."""
    clock = Clock()
    erp = FakeErpConnector(clock=clock)
    techmart = next(c for c in erp.customers.values() if c.name.startswith("TechMart"))
    erp.customers[techmart.erp_id] = dataclasses.replace(techmart, trn=None)
    await setup.sync(erp)
    clock.now += dt.timedelta(hours=1)
    erp.customers[techmart.erp_id] = dataclasses.replace(
        techmart, trn="100000000000001", updated_at=clock.now
    )
    report = await setup.sync(erp)
    assert report.customers_updated == 1
    row = await setup.one("SELECT trn FROM customers WHERE name = 'TechMart Electronics LLC'")
    assert row.trn == "100000000000001"
