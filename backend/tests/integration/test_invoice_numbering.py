"""Each company's own invoice number format against Postgres (fix list P2-17).

The live run of 22 Dec: a new company's Odoo numbered its invoices `INV/2026/00001`. The
proof: a tenant whose ERP sync brings Odoo-style numbers gets the format from its ERP
(source `erp`, audited once), and a bank line that writes one of them as `INV 2026 00053`
is matched to it; a format an admin set, or one already read from the ERP, is never
replaced by a later sync.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.auth.approvals import seed_default_limits
from cashflow.bankfiles.ingest import ingest_bank_file
from cashflow.connectors.base import InvoiceDTO
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ActorType, ConnectionKind
from cashflow.matching.service import match_new_lines
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import (
    drop_tenant,
    migrate_test_db,
    register_corpus_accounts,
    running_app,
)

pytestmark = pytest.mark.integration

TABLES = (
    "outbox",
    "approvals",
    "ar_tasks",
    "payment_allocations",
    "bank_lines",
    "bank_statements",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "connections",
    "approval_limits",
)
ODOO = r"INV/\d{4}/\d{5}"
ACCOUNT = "AE399910000000000000003"  # one of the demo seller's accounts (master_data.json)


def odoo_number(corpus_number: str) -> str:
    """`INV-2026-0053` → `INV/2026/00053`: Odoo's default numbering, 5-digit serials."""
    _, year, serial = corpus_number.split("-")
    return f"INV/{year}/{int(serial):05d}"


def odoo_erp() -> FakeErpConnector:
    erp = FakeErpConnector()
    erp.invoices = {
        k: dataclasses.replace(v, number=odoo_number(v.number)) for k, v in erp.invoices.items()
    }
    return erp


class World:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID, connection_id: uuid.UUID) -> None:
        self.app, self.tenant_id, self.connection_id = app, tenant_id, connection_id

    async def sync(self, erp: FakeErpConnector) -> Any:
        return await run_erp_sync(
            self.app.state.sessionmaker, self.tenant_id, self.connection_id, erp
        )

    async def one(self, sql: str, **params: object) -> Any:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            return (await s.execute(text(sql), params)).one()

    async def scalar(self, sql: str, **params: object) -> Any:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            return (await s.execute(text(sql), params)).scalar_one()

    async def execute(self, sql: str, **params: object) -> None:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            await s.execute(text(sql), params)

    async def format(self) -> tuple[str, str]:
        row = await self.one(
            "SELECT invoice_number_pattern AS p, invoice_number_pattern_source AS s FROM tenants"
        )
        return row.p, row.s

    async def inferred_audits(self) -> int:
        return int(
            await self.scalar(
                "SELECT count(*) FROM audit_log WHERE action = 'invoice_number_pattern.inferred'"
            )
        )


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        tid = uuid.uuid4()
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await s.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
                {"i": tid, "s": f"nf-{tid.hex[:8]}"},
            )
            await seed_default_limits(s, tid)
            conn = await create_connection(
                s,
                kms_from_settings(app.state.settings),
                tenant_id=tid,
                kind=ConnectionKind.ODOO,
                display_name="New company Odoo",
                config={"url": "http://fake", "database": "x"},
                secret="k",  # noqa: S106  (a test value; the fake ERP ignores it)
            )
        await register_corpus_accounts(app, tid)
        w = World(app, tid, conn.id)
        yield w
        await drop_tenant(app, tid, TABLES)


def _statement(description: str, credit: str) -> bytes:
    """A one-line bank export in the corpus CSV layout."""
    return (
        "Account Name,New Company LLC\n"
        f"Account Number,{ACCOUNT}\n"
        "Currency,AED\n"
        "Statement Date,03/11/2026\n"
        "\n"
        "Transaction Date,Value Date,Description,Reference,Debit,Credit,Balance\n"
        '03/11/2026,03/11/2026,OPENING BALANCE,,,,"100,000.00"\n'
        f'03/11/2026,03/11/2026,{description},FT26307Z1,,"{credit}","269,000.00"\n'
    ).encode()


# ================================================================== the proof
async def test_the_erp_s_numbering_becomes_the_format_and_a_bank_line_matches(
    world: World,
) -> None:
    assert await world.format() == (r"INV-\d{4}-\d{4}", "default")
    await world.sync(odoo_erp())
    assert await world.format() == (ODOO, "erp")
    assert await world.inferred_audits() == 1
    audit = await world.one(
        "SELECT actor_type, details FROM audit_log WHERE action = 'invoice_number_pattern.inferred'"
    )
    assert audit.actor_type == "system"
    assert audit.details["before"] == {"pattern": r"INV-\d{4}-\d{4}", "source": "default"}
    assert audit.details["after"] == {"pattern": ODOO, "source": "erp"}
    assert audit.details["share_fitting"] == 1.0

    # Emirates Retail's INV-2026-0053 (AED 169,000.00, open) is INV/2026/00053 in this ERP;
    # the bank writes it with spaces.
    await ingest_bank_file(
        world.app.state.sessionmaker,
        MemoryObjectStore(),
        tenant_id=world.tenant_id,
        file_name="new_company_2026-11-03.csv",
        data=_statement("EMIRATES RETAIL HLDG INV 2026 00053", "169,000.00"),
        actor_type=ActorType.SYSTEM,
        actor_id=None,
    )
    (outcome,) = await match_new_lines(world.app.state.sessionmaker, world.tenant_id)
    assert outcome.allocations == {"INV/2026/00053": Decimal("169000.00")}


async def test_a_format_from_the_erp_is_read_once(world: World) -> None:
    erp = odoo_erp()
    await world.sync(erp)
    await world.execute("UPDATE tenants SET invoice_number_pattern = 'INV/[0-9]{4}/[0-9]{5}'")
    # A new invoice in yet another numbering: the source is `erp`, nothing is read again.
    first = next(iter(erp.invoices.values()))
    erp.invoices["invoice-new"] = _new_invoice(first, "FAC-000001")
    report = await world.sync(erp)
    assert report.invoices_created == 1
    assert await world.format() == ("INV/[0-9]{4}/[0-9]{5}", "erp")
    assert await world.inferred_audits() == 1


async def test_an_admin_s_format_is_never_replaced_by_a_sync(world: World) -> None:
    await world.execute(
        "UPDATE tenants SET invoice_number_pattern = :p, invoice_number_pattern_source = 'admin'",
        p=r"X-\d{3}",
    )
    report = await world.sync(odoo_erp())
    assert report.invoices_created > 0
    assert await world.format() == (r"X-\d{3}", "admin")
    assert await world.inferred_audits() == 0


async def test_invoices_that_fit_the_default_leave_it_alone(world: World) -> None:
    await world.sync(FakeErpConnector())  # the corpus: INV-2026-0001 ...
    assert await world.format() == (r"INV-\d{4}-\d{4}", "default")
    assert await world.inferred_audits() == 0


def _new_invoice(like: InvoiceDTO, number: str) -> InvoiceDTO:
    return dataclasses.replace(like, erp_id="invoice-new", number=number)
