"""The AI step and re-matching against Postgres (BUILD_GUIDE 2.4a), with a scripted gateway.

The world of the matching tests (corpus ERP synced, 13 bank files loaded). What it proves:
- an AI answer that passes the checks becomes a proposal **for a person** (`review`), even
  at a claimed confidence of 0.99; the line's "unmatched payment" task is closed;
- an AI answer naming an invoice that isn't a candidate is rejected: the line stays
  `unmatched` with its task, and the audit says why;
- a line that is no longer `unmatched` is left alone, with no model call;
- re-matching: a payment whose invoice wasn't in our books yet is decided by the rules once
  the invoice arrives (here it is auto-applied: rule R1), and its task is closed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any, cast

import pytest
from sqlalchemy import text

from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import BankReferenceFactsV2, MatchAllocation, MatchVerdict
from cashflow.matching.service import ai_match_line, match_new_lines, rematch_unmatched
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app
from tests.integration.test_cash_matching import TABLES, World, _build

pytestmark = pytest.mark.integration

DFM_LINE = ("statement_2026-11-05.mt940", 1)  # "TT TRF - Dubai Fashion Mart - INV-2026-0033"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with running_app() as app:
        w = await _build(app)
        yield w
        await drop_tenant(app, w.tenant_id, TABLES)


class ScriptedGateway:
    def __init__(self, *answers: Any) -> None:
        self.answers, self.calls = list(answers), 0

    async def complete(self, **kw: Any) -> Any:
        self.calls += 1

        class Result:
            # A model with a committed 2.4b map: it is synthetic, so the gate stays closed.
            model = "claude-sonnet-5-5"
            value = self.answers.pop(0)

        return Result()


def facts() -> BankReferenceFactsV2:
    return BankReferenceFactsV2(
        invoice_refs=[],
        payer_name=None,
        mentions_bank_charges=False,
        language="en",
        payment_kind="customer_payment",
    )


def verdict(number: str, amount: str, confidence: float = 0.99) -> MatchVerdict:
    return MatchVerdict(
        allocations=[MatchAllocation(invoice_number=number, amount=amount)],
        confidence=confidence,
        reason="the only open invoice of this amount",
    )


async def unmatched_line(w: World) -> Any:
    """The first unmatched line, and one of its candidates (from its task)."""
    async with w.tx() as s:
        return (
            await s.execute(
                text(
                    "SELECT l.id, l.amount, t.details->'candidates'->0->>'number' AS number,"
                    " t.details->'candidates'->0->>'open' AS open"
                    " FROM bank_lines l JOIN ar_tasks t"
                    " ON t.details->>'bank_line_id' = l.id::text AND t.status = 'open'"
                    " WHERE l.status = 'unmatched'"
                    " AND jsonb_array_length(t.details->'candidates') > 0"
                    " ORDER BY l.value_date, l.line_no LIMIT 1"
                )
            )
        ).one()


async def test_a_checked_ai_answer_goes_to_a_person_never_auto(world: World) -> None:
    w = world
    await match_new_lines(w.app.state.sessionmaker, w.tenant_id)
    line = await unmatched_line(w)
    amount = min(line.amount, Decimal(line.open))
    gw = ScriptedGateway(facts(), verdict(line.number, f"{amount:.2f}", confidence=0.99))
    out = await ai_match_line(w.app.state.sessionmaker, cast(LlmGateway, gw), w.tenant_id, line.id)
    assert out.status.value == "review"  # 0.99 claimed, still a person's decision (8.3)
    assert out.method == "ai:match_ambiguous@v2"
    assert (
        await w.scalar("SELECT status FROM payment_allocations WHERE bank_line_id = :l", l=line.id)
        == "pending_review"
    )
    assert (
        await w.scalar(
            "SELECT status FROM ar_tasks"
            " WHERE details->>'bank_line_id' = :l AND kind = 'unmatched_cash'",
            l=str(line.id),
        )
        == "done"
    )

    # Again on the same line: no longer unmatched, so no model call at all.
    again = ScriptedGateway()
    await ai_match_line(w.app.state.sessionmaker, cast(LlmGateway, again), w.tenant_id, line.id)
    assert again.calls == 0


async def test_an_invented_invoice_is_rejected_and_the_line_waits(world: World) -> None:
    w = world
    await match_new_lines(w.app.state.sessionmaker, w.tenant_id)
    line = await unmatched_line(w)
    gw = ScriptedGateway(facts(), verdict("INV-2026-9999", "1.00"))
    out = await ai_match_line(w.app.state.sessionmaker, cast(LlmGateway, gw), w.tenant_id, line.id)
    assert out.status.value == "unmatched"
    assert (
        await w.scalar(
            "SELECT details->>'reason' FROM audit_log WHERE action = 'bank_line.ai_no_match'"
            " AND subject_id = :l",
            l=line.id,
        )
        == "AI answer rejected: INV-2026-9999 1.00"
    )
    assert (
        await w.scalar(
            "SELECT count(*) FROM ar_tasks WHERE details->>'bank_line_id' = :l AND status = 'open'",
            l=str(line.id),
        )
        == 1
    )
    # ...and the person working that task sees why the AI said no (2.8).
    assert (
        await w.scalar(
            "SELECT details->>'ai_reason' FROM ar_tasks"
            " WHERE details->>'bank_line_id' = :l AND status = 'open'",
            l=str(line.id),
        )
        == "AI answer rejected: INV-2026-9999 1.00"
    )


async def test_a_payment_before_its_invoice_is_matched_after_the_sync(world: World) -> None:
    w = world
    # The invoice isn't in our books yet when the payment arrives (here: hidden as cancelled).
    async with w.tx() as s:
        await s.execute(
            text("UPDATE invoices SET status = 'cancelled' WHERE number = 'INV-2026-0033'")
        )
    await match_new_lines(w.app.state.sessionmaker, w.tenant_id)
    line = await w.line(DFM_LINE)
    assert line.status == "unmatched"
    # The next ERP sync brings it; re-matching runs the rules again.
    async with w.tx() as s:
        await s.execute(text("UPDATE invoices SET status = 'open' WHERE number = 'INV-2026-0033'"))
    decided = await rematch_unmatched(w.app.state.sessionmaker, w.tenant_id)
    assert line.id in {o.bank_line_id for o in decided}
    assert (await w.line(DFM_LINE)).status == "auto_applied"
    assert (
        await w.scalar(
            "SELECT status FROM ar_tasks"
            " WHERE details->>'bank_line_id' = :l AND kind = 'unmatched_cash'",
            l=str(line.id),
        )
        == "done"
    )
    # Once more: nothing left to decide for that line, no churn.
    again = await rematch_unmatched(w.app.state.sessionmaker, w.tenant_id)
    assert line.id not in {o.bank_line_id for o in again}
