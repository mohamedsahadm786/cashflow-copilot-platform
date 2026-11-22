"""Cash matching against Postgres (BUILD_GUIDE 1.8 steps 4 and 6; BLUEPRINT 5.4, 6, 8).

The world: the corpus ERP synced (10 customers, 100 invoices), all 13 bank files loaded
(39 credit lines). The phase's proof:
- the database decides every line exactly as the eval does (same rule, same invoices);
- only R1 auto-applies (threshold 0.98), the rest waits for a human or is a task;
- the money invariants hold: never more than the payment, never below an invoice's 0,
  applying twice (or at the same moment) moves the money once.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.auth.approvals import Approver, approve, seed_default_limits
from cashflow.bankfiles.ingest import ingest_bank_file
from cashflow.config import REPO_ROOT
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ActorType, ApprovalSubject, ConnectionKind, Role
from cashflow.matching.service import (
    ApplyError,
    LineOutcome,
    apply_proposal,
    match_new_lines,
)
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
    "users",
)
BANK_DIR = REPO_ROOT / "corpus" / "bank_statements"
MASTER = json.loads((REPO_ROOT / "corpus" / "master_data.json").read_text(encoding="utf-8"))
AL_NOOR_BULK = ("statement_2026-11-08.mt940", 3)  # INV-2026-0081 + 0082, AED 89,950
DFM_OVERPAID = ("statement_2026-11-08.mt940", 1)  # names 0033 (paid on 5 Nov) + 0039
ONLY_PAYMENT = ("camt053_2026-10-30.xml", 2)  # "PAYMENT", AED 83,100


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


def _eval() -> Any:
    spec = importlib.util.spec_from_file_location("cash_eval", REPO_ROOT / "evals/cash/run.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class World:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID, users: dict[Role, uuid.UUID]) -> None:
        self.app, self.tenant_id, self.users = app, tenant_id, users

    def tx(self) -> Any:
        return tenant_transaction(self.app.state.sessionmaker, self.tenant_id)

    async def scalar(self, sql: str, **params: object) -> Any:
        async with self.tx() as s:
            return (await s.execute(text(sql), params)).scalar_one()

    async def line(self, key: tuple[str, int]) -> Any:
        async with self.tx() as s:
            return (
                await s.execute(
                    text(
                        "SELECT l.id, l.status, l.amount, l.unapplied_amount FROM bank_lines l"
                        " JOIN bank_statements b ON b.id = l.statement_id"
                        " WHERE b.file_name = :f AND l.line_no = :n"
                    ),
                    {"f": key[0], "n": key[1]},
                )
            ).one()

    async def proposal(self, key: tuple[str, int]) -> uuid.UUID:
        line = await self.line(key)
        return uuid.UUID(
            str(
                await self.scalar(
                    "SELECT DISTINCT proposal_id FROM payment_allocations WHERE bank_line_id = :l",
                    l=line.id,
                )
            )
        )

    async def approve(self, proposal_id: uuid.UUID, role: Role = Role.CONTROLLER) -> None:
        who = Approver(self.users[role], self.tenant_id, role)
        async with self.tx() as s:
            await approve(s, who, ApprovalSubject.PAYMENT_PROPOSAL, proposal_id)

    async def apply(self, proposal_id: uuid.UUID) -> Any:
        async with self.tx() as s:
            return await apply_proposal(
                s,
                self.tenant_id,
                proposal_id,
                actor_type=ActorType.USER,
                actor_id=self.users[Role.CONTROLLER],
            )

    async def invoice(self, number: str) -> Any:
        async with self.tx() as s:
            return (
                await s.execute(
                    text("SELECT open_amount, status FROM invoices WHERE number = :n"),
                    {"n": number},
                )
            ).one()


async def _build(app: FastAPI) -> World:
    tid = uuid.uuid4()
    users: dict[Role, uuid.UUID] = {}
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"cm-{tid.hex[:8]}"},
        )
        for role in (Role.ANALYST, Role.CONTROLLER):
            users[role] = (
                await s.execute(
                    text(
                        "INSERT INTO users (tenant_id, email, display_name, role)"
                        " VALUES (:t, :e, :e, :r) RETURNING id"
                    ),
                    {"t": tid, "e": f"{role.value}@example.ae", "r": role.value},
                )
            ).scalar_one()
        await seed_default_limits(s, tid)
        conn = await create_connection(
            s,
            kms_from_settings(app.state.settings),
            tenant_id=tid,
            kind=ConnectionKind.ODOO,
            display_name="Rimalcrest Odoo",
            config={"url": "http://fake", "database": "x"},
            secret="k",  # noqa: S106  (a test value; the fake ERP ignores it)
        )
    await register_corpus_accounts(app, tid)
    await run_erp_sync(app.state.sessionmaker, tid, conn.id, FakeErpConnector())
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        for c in MASTER["customers"]:  # aliases are kept by the AR team, not the ERP
            await s.execute(
                text("UPDATE customers SET aliases = :a WHERE name = :n"),
                {"a": c["aliases"], "n": c["name"]},
            )
    store = MemoryObjectStore()
    for path in sorted(BANK_DIR.iterdir()):
        await ingest_bank_file(
            app.state.sessionmaker,
            store,
            tenant_id=tid,
            file_name=path.name,
            data=path.read_bytes(),
            actor_type=ActorType.SYSTEM,
            actor_id=None,
        )
    return World(app, tid, users)


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        w = await _build(app)
        yield w
        await drop_tenant(app, w.tenant_id, TABLES)


@pytest.fixture
async def matched(world: World) -> tuple[World, list[LineOutcome]]:
    return world, await match_new_lines(world.app.state.sessionmaker, world.tenant_id)


# ================================================================== the proof


async def test_the_database_decides_like_the_eval(matched: tuple[World, list[LineOutcome]]) -> None:
    w, outcomes = matched
    assert len(outcomes) == 39
    statuses = {o.status.value: 0 for o in outcomes}
    for o in outcomes:
        statuses[o.status.value] += 1
    assert statuses == {"auto_applied": 12, "review": 17, "unmatched": 10}

    by_line = {o.bank_line_id: o for o in outcomes}
    report = _eval().evaluate()
    for r in report["results"]:
        line = await w.line((r["file"], r["line_no"]))
        got = by_line[line.id]
        assert got.method == r["method"], (r["file"], r["line_no"])
        assert {k: f"{v:.2f}" for k, v in got.allocations.items()} == r["got"]

    # The 12 auto-applied R1 lines: 12 invoices paid, 12 payment events, nothing over-applied.
    events = "SELECT count(*) FROM outbox WHERE event_type = 'ar.payment.applied'"
    assert await w.scalar(events) == 12
    assert await w.scalar("SELECT count(*) FROM payment_allocations WHERE status = 'applied'") == 12
    assert (
        await w.scalar("SELECT count(*) FROM payment_allocations WHERE status = 'pending_review'")
        == 29
    )  # 17 proposals: 11 x R3 (10 pairs + 1 triple = 23 rows) + 6 single-invoice ones
    assert await w.scalar("SELECT count(*) FROM ar_tasks WHERE kind = 'unmatched_cash'") == 10
    assert (
        await w.scalar(
            "SELECT count(*) FROM bank_lines WHERE direction = 'credit' AND unapplied_amount < 0"
        )
        == 0
    )
    assert (await w.invoice("INV-2026-0008")).status == "paid"


async def test_matching_twice_changes_nothing(matched: tuple[World, list[LineOutcome]]) -> None:
    w, _ = matched
    before = await w.scalar("SELECT count(*) FROM payment_allocations")
    assert await match_new_lines(w.app.state.sessionmaker, w.tenant_id) == []
    assert await w.scalar("SELECT count(*) FROM payment_allocations") == before


async def test_approve_then_apply_moves_the_money_once(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    pid = await w.proposal(AL_NOOR_BULK)
    await w.approve(pid)
    first = await w.apply(pid)
    assert (first.applied, first.total, first.unapplied_left) == (
        True,
        Decimal("89950.00"),
        Decimal("0.00"),
    )
    assert (await w.invoice("INV-2026-0081")).status == "paid"
    assert (await w.invoice("INV-2026-0082")).status == "paid"
    assert (await w.line(AL_NOOR_BULK)).status == "applied"
    events = "SELECT count(*) FROM outbox WHERE event_type = 'ar.payment.applied'"
    assert await w.scalar(events) == 12 + 2  # one per invoice

    again = await w.apply(pid)  # invariant 3: a retry or a double click
    assert again.applied is False
    assert await w.scalar(events) == 14
    assert (
        await w.scalar(
            "SELECT count(*) FROM audit_log WHERE action = 'payment_proposal.applied'"
            " AND subject_id = :p",
            p=pid,
        )
        == 1
    )


async def test_two_applies_at_the_same_moment_apply_once(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    pid = await w.proposal(AL_NOOR_BULK)
    await w.approve(pid)
    results = await asyncio.gather(w.apply(pid), w.apply(pid))
    assert sorted(r.applied for r in results) == [False, True]
    assert (await w.invoice("INV-2026-0081")).open_amount == Decimal("0.00")
    assert (
        await w.scalar("SELECT count(*) FROM outbox WHERE event_type = 'ar.payment.applied'") == 14
    )


async def test_an_unapproved_proposal_is_not_applied(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    pid = await w.proposal(AL_NOOR_BULK)
    with pytest.raises(ApplyError) as e:
        await w.apply(pid)
    assert (e.value.slug, e.value.detail) == ("not-approved", "pending_review")


async def test_an_invoice_changed_since_the_proposal_is_refused(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    pid = await w.proposal(AL_NOOR_BULK)
    await w.approve(pid)
    async with w.tx() as s:  # the ERP took a partial payment on 0082 in the meantime
        await s.execute(
            text(
                "UPDATE invoices SET open_amount = 50000, status = 'partially_paid'"
                " WHERE number = 'INV-2026-0082'"
            )
        )
    with pytest.raises(ApplyError) as e:
        await w.apply(pid)
    assert e.value.slug == "invoice-changed"  # invariant 2: never below 0
    # Nothing moved: the whole transaction rolled back.
    assert (await w.invoice("INV-2026-0081")).open_amount == Decimal("36680.00")
    assert (await w.line(AL_NOOR_BULK)).status == "review"


async def test_allocations_above_the_payment_are_refused(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    pid = await w.proposal(AL_NOOR_BULK)
    await w.approve(pid)
    async with w.tx() as s:  # a bug or a tampered row: 0081's share grows by 1 fils
        await s.execute(
            text(
                "UPDATE payment_allocations SET amount = amount + 0.01 WHERE proposal_id = :p"
                " AND amount = 36680.00"
            ),
            {"p": pid},
        )
    with pytest.raises(ApplyError) as e:
        await w.apply(pid)
    assert e.value.slug == "over-allocated"  # invariant 1


async def test_an_overpayment_leaves_the_rest_as_a_task(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    pid = await w.proposal(DFM_OVERPAID)
    await w.approve(pid)
    result = await w.apply(pid)
    assert (result.total, result.unapplied_left) == (Decimal("108000.00"), Decimal("149760.00"))
    assert result.task_id is not None
    line = await w.line(DFM_OVERPAID)
    assert (line.status, line.unapplied_amount) == ("applied", Decimal("149760.00"))
    assert (await w.invoice("INV-2026-0039")).status == "paid"
    title = await w.scalar("SELECT title FROM ar_tasks WHERE id = :t", t=result.task_id)
    assert title == "AED 149,760.00 left over from a payment of AED 257,760.00"


async def test_an_unmatched_line_is_a_task_with_its_candidates(
    matched: tuple[World, list[LineOutcome]],
) -> None:
    w, _ = matched
    line = await w.line(ONLY_PAYMENT)
    assert line.status == "unmatched"
    details = await w.scalar(
        "SELECT details FROM ar_tasks WHERE details->>'bank_line_id' = :l", l=str(line.id)
    )
    assert [c["number"] for c in details["candidates"]] == ["INV-2026-0088"]
    assert details["reason"] == "No rule fired; candidates for a human"
