"""The sales-hold rule (phase 4.0, `cashflow.crm.holds.judge`): a table of edges.

`today` is always given: the rule never reads a clock (the 3.10 lesson: no date from outside,
and no test that depends on the real date). Defaults: AED 100,000.00, 90 days.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from cashflow.crm.holds import AED, DealFacts, HoldSettings, Verdict, judge, uae_today
from cashflow.db.enums import SalesHoldRelease as R

TODAY = dt.date(2026, 11, 10)
DEFAULTS = HoldSettings()


def deal(
    amount: str | None = "100000.00",
    *,
    currency: str | None = AED,
    days: int | None = 30,
    closed: bool = False,
    linked: bool = True,
    deleted: bool = False,
) -> DealFacts:
    return DealFacts(
        amount=None if amount is None else Decimal(amount),
        currency=currency,
        close_date=None if days is None else TODAY + dt.timedelta(days=days),
        is_closed=closed,
        linked=linked,
        deleted=deleted,
    )


@pytest.mark.parametrize(
    ("facts", "verdict", "why"),
    [
        # the amount: at least the minimum, in AED
        (deal("100000.00"), Verdict.HOLD, None),
        (deal("99999.99"), Verdict.NONE, R.BELOW_AMOUNT),
        (deal("100000.01"), Verdict.HOLD, None),
        (deal(None), Verdict.NONE, R.BELOW_AMOUNT),
        (deal("0.00"), Verdict.NONE, R.BELOW_AMOUNT),
        # the window: today .. today + 90, both ends inside
        (deal(days=0), Verdict.HOLD, None),
        (deal(days=90), Verdict.HOLD, None),
        (deal(days=91), Verdict.NONE, R.OUT_OF_WINDOW),
        (deal(days=-1), Verdict.NONE, R.OUT_OF_WINDOW),  # the close date passed
        (deal(days=None), Verdict.NONE, R.OUT_OF_WINDOW),
        # closed, deleted, unlinked: never a hold, whatever the amount
        (deal("500000.00", closed=True), Verdict.NONE, R.DEAL_CLOSED),
        (deal("500000.00", deleted=True), Verdict.NONE, R.DEAL_DELETED),
        (deal("500000.00", linked=False), Verdict.NONE, R.UNLINKED),
        # another currency: never compared, a task for a person instead
        (deal("60000.00", currency="USD"), Verdict.CURRENCY_TASK, R.NOT_AED),
        (deal("1.00", currency="EUR"), Verdict.CURRENCY_TASK, R.NOT_AED),
        (deal("500000.00", currency=None), Verdict.CURRENCY_TASK, R.NOT_AED),
        # ... but only for a deal that would otherwise be judged
        (deal("60000.00", currency="USD", days=120), Verdict.NONE, R.OUT_OF_WINDOW),
        (deal("60000.00", currency="USD", closed=True), Verdict.NONE, R.DEAL_CLOSED),
    ],
)
def test_the_rule(facts: DealFacts, verdict: Verdict, why: R | None) -> None:
    assert judge(facts, DEFAULTS, TODAY) == (verdict, why)


def test_the_tenant_settings_move_both_edges() -> None:
    strict = HoldSettings(min_amount=Decimal("250000.00"), window_days=30)
    assert judge(deal("249999.99"), strict, TODAY)[0] is Verdict.NONE
    assert judge(deal("250000.00", days=30), strict, TODAY)[0] is Verdict.HOLD
    assert judge(deal("250000.00", days=31), strict, TODAY) == (Verdict.NONE, R.OUT_OF_WINDOW)


def test_the_same_deal_leaves_the_window_as_days_pass() -> None:
    d = deal(days=10)
    assert judge(d, DEFAULTS, TODAY)[0] is Verdict.HOLD
    assert judge(d, DEFAULTS, TODAY + dt.timedelta(days=10))[0] is Verdict.HOLD
    assert judge(d, DEFAULTS, TODAY + dt.timedelta(days=11))[1] is R.OUT_OF_WINDOW


@pytest.mark.parametrize(
    ("utc", "uae"),
    [
        (dt.datetime(2026, 11, 10, 19, 59, tzinfo=dt.UTC), dt.date(2026, 11, 10)),
        (dt.datetime(2026, 11, 10, 20, 0, tzinfo=dt.UTC), dt.date(2026, 11, 11)),  # 00:00 GST
    ],
)
def test_today_is_the_uae_date(utc: dt.datetime, uae: dt.date) -> None:
    assert uae_today(utc) == uae
