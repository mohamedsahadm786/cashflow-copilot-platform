"""The dashboard's metrics (phase 4.6), each on a small hand-built fixture whose expected
numbers are worked out by hand in the test: DSO (incl. nothing invoiced), the aging bucket
edges, the top-10 order, the cash split (refunds out of the denominator, only R1 counted as
auto-applied), open tasks by the inbox's reason codes, and the MCP tool and the dashboard
reading the same aging function."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.enums import BankLineStatus as S
from cashflow.mcp import queries as q
from cashflow.metrics import aging
from cashflow.metrics import dashboard as d

AS_OF = dt.date(2026, 11, 10)
NOW = dt.datetime(2026, 11, 10, 12, 0, tzinfo=dt.UTC)
A = uuid.UUID("00000000-0000-4000-8000-00000000000a")
B = uuid.UUID("00000000-0000-4000-8000-00000000000b")
C = uuid.UUID("00000000-0000-4000-8000-00000000000c")


def due(days_overdue: int) -> dt.date:
    return AS_OF - dt.timedelta(days=days_overdue)


def sl(cid: uuid.UUID, days: int, amount: str, count: int = 1, cur: str = "AED") -> aging.OpenSlice:
    name = {A: "Alpha Trading", B: "Beta Foods", C: "Gamma Clinic"}[cid]
    return aging.OpenSlice(
        cid, name.split()[0].lower(), name, cur, due(days), Decimal(amount), count
    )


# ------------------------------------------------------------------ DSO


def test_dso_is_ar_over_90_day_sales_times_90() -> None:
    # 30,000 open ÷ 90,000 invoiced x 90 = 30.0 days
    assert d.dso(Decimal("30000.00"), Decimal("90000.00")) == ("30.0", None)
    # 24,085 ÷ 100,000 x 90 = 21.6765 → 21.7 (half up, 1 decimal)
    assert d.dso(Decimal("24085.00"), Decimal("100000.00")) == ("21.7", None)
    # AR larger than the period's sales: 250,000 ÷ 50,000 x 90 = 450.0
    assert d.dso(Decimal("250000"), Decimal("50000")) == ("450.0", None)


def test_dso_with_nothing_invoiced_is_none_with_a_reason_never_a_division() -> None:
    days, reason = d.dso(Decimal("12600.00"), Decimal("0"))
    assert days is None and reason is not None and "90 days" in reason


def test_dso_block_window_is_the_90_days_ending_on_as_of() -> None:
    b = d.dso_block(Decimal("30000"), Decimal("90000"), 4, AS_OF)
    assert (b.window_from, b.window_to) == (dt.date(2026, 8, 13), AS_OF)  # 89 days back
    assert (b.days, b.ar_open, b.invoiced, b.invoiced_count) == ("30.0", "30000.00", "90000.00", 4)
    assert b.source.startswith("https://corporatefinanceinstitute.com/")
    assert b.as_of == AS_OF and "x 90" in b.definition


# ------------------------------------------------------------------ aging


@pytest.mark.parametrize(
    ("days", "bucket"),
    [(-5, 0), (0, 0), (1, 1), (30, 1), (31, 2), (60, 2), (61, 3), (90, 3), (91, 4), (400, 4)],
)
def test_bucket_edges(days: int, bucket: int) -> None:
    assert aging.bucket(days) == bucket


def test_aging_buckets_on_the_day_boundaries() -> None:
    # One invoice on each edge; amounts are powers of ten so each bucket's sum reads off.
    slices = [
        sl(A, -5, "1"),  # current
        sl(A, 0, "2"),  # current (due today)
        sl(A, 1, "10"),  # 1-30
        sl(B, 30, "20"),  # 1-30
        sl(B, 31, "100"),  # 31-60
        sl(B, 60, "200"),  # 31-60
        sl(C, 61, "1000"),  # 61-90
        sl(C, 90, "2000", count=2),  # 61-90 (two invoices due the same day)
        sl(C, 91, "10000"),  # 90+
    ]
    r = aging.age(slices, AS_OF)
    t = r.totals["AED"]
    assert t.amounts == [Decimal(3), Decimal(30), Decimal(300), Decimal(3000), Decimal(10000)]
    assert t.counts == [2, 2, 2, 3, 1]
    assert (t.total_open, t.total_overdue) == (Decimal(13333), Decimal(13330))
    assert (t.open_count, t.overdue_count) == (10, 8)

    block = d.aging_block(r, AS_OF)
    assert [(b.key, b.amount, b.count) for b in block.buckets] == [
        ("current", "3.00", 2),
        ("days_1_30", "30.00", 2),
        ("days_31_60", "300.00", 2),
        ("days_61_90", "3000.00", 3),
        ("days_over_90", "10000.00", 1),
    ]
    assert (block.total, block.total_count) == ("13333.00", 10)
    # Most overdue first: Gamma 13,000, Beta 320, Alpha 10.
    assert [(c.name, c.overdue, c.overdue_count, c.over_90) for c in block.top_overdue] == [
        ("Gamma Clinic", "13000.00", 4, "10000.00"),
        ("Beta Foods", "320.00", 3, "0.00"),  # days 30, 31, 60
        ("Alpha Trading", "10.00", 1, "0.00"),
    ]
    ar = d.ar_block(r, AS_OF)
    assert (ar.total_open, ar.open_count, ar.overdue, ar.overdue_count) == (
        "13333.00",
        10,
        "13330.00",
        8,
    )


def test_top_overdue_keeps_ten_skips_nothing_overdue_and_other_currencies() -> None:
    ids = [uuid.UUID(int=i + 1) for i in range(12)]
    slices = [
        aging.OpenSlice(cid, None, f"Cust {i:02d}", "AED", due(5), Decimal(100 + i), 1)
        for i, cid in enumerate(ids)
    ]
    slices.append(aging.OpenSlice(A, "alpha", "Alpha", "AED", due(-3), Decimal(999), 1))  # not due
    slices.append(aging.OpenSlice(B, "beta", "Beta", "USD", due(40), Decimal(5000), 1))
    block = d.aging_block(aging.age(slices, AS_OF), AS_OF)
    assert len(block.top_overdue) == 10
    assert block.top_overdue[0].name == "Cust 11" and block.top_overdue[-1].name == "Cust 02"
    assert all(c.name not in ("Alpha", "Beta") for c in block.top_overdue)
    assert block.other_currencies == ["USD"]
    assert block.total == f"{sum(100 + i for i in range(12)) + 999}.00"  # AED only


def test_a_customer_name_with_hidden_characters_is_shown_safely() -> None:
    s = aging.OpenSlice(A, "x", "Evil‮Corp", "AED", due(10), Decimal(5), 1)
    [row] = d.aging_block(aging.age([s], AS_OF), AS_OF).top_overdue
    assert "‮" not in row.name and "[U+202E]" in row.name


class _Rows:
    """Enough of an AsyncSession for `open_slices`: one execute → the grouped rows."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    async def execute(self, _stmt: object) -> list[tuple[Any, ...]]:
        return self.rows


async def test_the_mcp_tool_and_the_dashboard_read_the_same_aging() -> None:
    rows = [
        (A, "alpha", "Alpha Trading", "AED", due(0), Decimal("500.00"), 1),
        (A, "alpha", "Alpha Trading", "AED", due(45), Decimal("1200.50"), 2),
        (B, "beta", "Beta Foods", "AED", due(95), Decimal("7000.00"), 1),
        (C, "gamma", "Gamma Clinic", "AED", due(31), Decimal("250.25"), 1),
    ]
    session = cast(AsyncSession, _Rows(rows))
    mcp = await q.aging(session, AS_OF, "customer", 50, None)
    dash = d.aging_block(await aging.load_aging(session, AS_OF), AS_OF)
    [total] = mcp.totals
    mcp_buckets = [total.current, total.days_1_30, total.days_31_60, total.days_61_90,
                   total.days_over_90]  # fmt: skip
    assert mcp_buckets == [b.amount for b in dash.buckets]
    assert total.total_open == dash.total == "8950.75"
    assert [(r.customer.name, r.total_overdue) for r in mcp.customers if r.customer] == [
        (c.name, c.overdue) for c in dash.top_overdue
    ]


# ------------------------------------------------------------------ cash application


def test_each_line_status_has_one_outcome() -> None:
    assert d.classify_line(S.AUTO_APPLIED, True, False, False) == "auto_applied_r1"
    assert d.classify_line(S.AUTO_APPLIED, False, False, False) == "auto_applied_other"
    assert d.classify_line(S.APPLIED, False, False, False) == "approved_suggestion"
    assert d.classify_line(S.APPLIED, False, True, False) == "matched_by_hand"
    for waiting in (S.REVIEW, S.APPROVED, S.REJECTED):
        assert d.classify_line(waiting, False, False, False) == "waiting_review"
    assert d.classify_line(S.UNMATCHED, False, False, False) == "unmatched"
    assert d.classify_line(S.UNMATCHED, False, False, True) == "not_customer_payment"
    # A person later matched a line the AI had called a refund: it was a customer's payment.
    assert d.classify_line(S.APPLIED, False, True, True) == "matched_by_hand"
    for fresh in (S.NEW, S.MATCHING):
        assert d.classify_line(fresh, False, False, False) == "not_yet_matched"
    assert d.classify_line(S.IGNORED, False, False, False) is None


def test_cash_split_counts_only_r1_as_auto_and_leaves_refunds_out() -> None:
    G = d.LineGroup
    groups = [
        G(S.AUTO_APPLIED, True, False, False, 3),  # R1
        G(S.AUTO_APPLIED, False, False, False, 1),  # auto, not R1 (a calibrated AI one)
        G(S.APPLIED, False, False, False, 2),  # suggestion approved by a person
        G(S.APPLIED, False, True, False, 1),  # matched by hand
        G(S.REVIEW, False, False, False, 4),
        G(S.REJECTED, False, False, False, 1),  # back to review
        G(S.UNMATCHED, False, False, False, 1),
        G(S.UNMATCHED, False, False, True, 2),  # VAT refunds: outside the denominator
    ]
    c = d.cash_split(groups, AS_OF)
    # total = 3 + 1 + 2 + 1 + 4 + 1 + 1 = 13 (the 2 refunds excluded)
    assert c.total == 13 and c.excluded_not_customer == 2
    assert (c.auto_applied_r1.count, c.auto_applied_r1.pct) == (3, "23.1")  # 3/13 = 23.08 %
    assert c.auto_apply_rate == "23.1"
    assert (c.auto_applied_other.count, c.auto_applied_other.pct) == (1, "7.7")
    assert (c.approved_suggestion.count, c.approved_suggestion.pct) == (2, "15.4")
    assert (c.matched_by_hand.count, c.matched_by_hand.pct) == (1, "7.7")
    assert (c.waiting_review.count, c.waiting_review.pct) == (5, "38.5")
    assert (c.unmatched.count, c.unmatched.pct) == (1, "7.7")
    assert c.not_yet_matched.count == 0
    assert (c.window_from, c.window_to) == (dt.date(2026, 10, 12), AS_OF)  # 30 days
    assert c.label == "auto-apply rate (last 30 days)" and c.reason is None


def test_cash_split_with_only_refunds_has_no_rate() -> None:
    c = d.cash_split([d.LineGroup(S.UNMATCHED, False, False, True, 2)], AS_OF)
    assert (c.total, c.excluded_not_customer, c.auto_apply_rate) == (0, 2, None)
    assert c.auto_applied_r1 == d.DashCount(count=0, pct=None) and c.reason


def test_rate_rounds_half_up_to_one_decimal() -> None:
    assert d.rate(1, 8) == "12.5"
    assert d.rate(1, 3) == "33.3"
    assert d.rate(2, 3) == "66.7"
    assert d.rate(12, 39) == "30.8"
    assert d.rate(0, 0) is None


# ------------------------------------------------------------------ queues


def test_open_tasks_grouped_by_the_inboxs_reason_codes() -> None:
    old = NOW - dt.timedelta(hours=50, minutes=59)
    newer = NOW - dt.timedelta(hours=2)
    T = d.TaskGroup
    groups = [
        # The matcher writes a sentence: the kind stands in as the reason.
        T("unmatched_cash", "No rule fired; candidates for a human", False, 6, newer),
        T("unmatched_cash", "Several of the payer's open invoices have this amount", False, 4, old),
        T("manual_action", "collection_call_customer", False, 2, newer),
        T("manual_action", None, True, 1, None),  # the above-every-limit task (1.4b)
        T("einvoice_rejected", "invoice_einvoice_rejected", False, 1, newer),
    ]
    out = d.task_counts(groups, NOW)
    assert [(t.kind, t.reason, t.count, t.oldest_hours) for t in out] == [
        ("unmatched_cash", "unmatched_cash", 10, 50),
        ("manual_action", "collection_call_customer", 2, 2),
        ("einvoice_rejected", "invoice_einvoice_rejected", 1, 2),
        ("manual_action", "above_every_limit", 1, None),
    ]


def test_hours_since_floors_and_never_goes_negative() -> None:
    assert d.hours_since(None, NOW) is None
    assert d.hours_since(NOW - dt.timedelta(minutes=59), NOW) == 0
    assert d.hours_since(NOW - dt.timedelta(hours=26, minutes=30), NOW) == 26
    assert d.hours_since(NOW + dt.timedelta(minutes=5), NOW) == 0  # clock skew


def test_windows_and_uae_day_bounds() -> None:
    assert d.window(AS_OF, 1) == (AS_OF, AS_OF)
    assert d.window(AS_OF, 30) == (dt.date(2026, 10, 12), AS_OF)
    start, end = d.uae_bounds(dt.date(2026, 10, 12), AS_OF)
    # UAE midnight is 20:00 UTC the day before.
    assert start.astimezone(dt.UTC) == dt.datetime(2026, 10, 11, 20, 0, tzinfo=dt.UTC)
    assert end.astimezone(dt.UTC) == dt.datetime(2026, 11, 10, 20, 0, tzinfo=dt.UTC)


def test_money_is_two_decimal_strings_never_floats() -> None:
    assert d.money(Decimal("24085")) == "24085.00"
    assert d.money(Decimal("0.005")) == "0.01"
