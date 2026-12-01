"""Receivables aging: the one implementation behind the dashboard (4.6) and the MCP
`aging_summary` tool (4.4), so the two can never show different numbers.

    result = await load_aging(session, today)    # one SQL query, in the caller's tenant (RLS)
    result.totals["AED"].amounts                 # [current, 1-30, 31-60, 61-90, 90+]
    result.most_overdue()                        # (customer, currency) keys, most overdue first

**Definitions (BLUEPRINT 20):** an invoice is *open* when its status is `open` or
`partially_paid` and its `open_amount` > 0; *days overdue* = today - due date (UAE dates);
buckets: **current** (≤ 0 days: not yet due, due today included), **1-30**, **31-60**,
**61-90**, **90+** (≥ 91). Amounts are the stored open amounts (what is still owed now).

The database groups the open invoices by customer, currency and due date (one row per
distinct due date, not per invoice); bucketing stays in Python (`bucket`, `age`) so the
boundaries are one pure, unit-tested function.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.collections.cadence import days_overdue
from cashflow.collections.case import OPEN_INVOICE
from cashflow.db.models.customers import Customer, Invoice

BUCKET_KEYS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90")
BUCKET_LABELS = ("Current (not yet due)", "1-30 days", "31-60 days", "61-90 days", "90+ days")
DEFINITION = (
    "Open invoices (status open or partially paid, open amount > 0) by days past the due "
    "date at the as-of date (UAE): current = not yet due (0 days or fewer), then 1-30, "
    "31-60, 61-90 and over 90 days. Amounts are the open amounts still owed."
)


def bucket(days: int) -> int:
    """0 current (≤ 0), 1: 1-30, 2: 31-60, 3: 61-90, 4: over 90."""
    if days <= 0:
        return 0
    if days <= 30:
        return 1
    if days <= 60:
        return 2
    if days <= 90:
        return 3
    return 4


@dataclass(frozen=True, slots=True)
class OpenSlice:
    """Open invoices of one customer, in one currency, sharing one due date."""

    customer_id: uuid.UUID
    code: str | None
    name: str
    currency: str
    due_date: dt.date
    amount: Decimal
    count: int


@dataclass(slots=True)
class Buckets:
    amounts: list[Decimal] = field(default_factory=lambda: [Decimal(0)] * 5)
    counts: list[int] = field(default_factory=lambda: [0] * 5)

    def add(self, i: int, amount: Decimal, count: int) -> None:
        self.amounts[i] += amount
        self.counts[i] += count

    @property
    def total_open(self) -> Decimal:
        return sum(self.amounts, Decimal(0))

    @property
    def total_overdue(self) -> Decimal:
        return sum(self.amounts[1:], Decimal(0))

    @property
    def open_count(self) -> int:
        return sum(self.counts)

    @property
    def overdue_count(self) -> int:
        return sum(self.counts[1:])


@dataclass(slots=True)
class Aging:
    today: dt.date
    totals: dict[str, Buckets]  # per currency
    customers: dict[tuple[uuid.UUID, str], Buckets]  # per (customer, currency)
    who: dict[uuid.UUID, tuple[str | None, str]]  # customer → (code, name)

    def most_overdue(self) -> list[tuple[uuid.UUID, str]]:
        """Every (customer, currency), most overdue first, then by name (what a controller
        looks at first); stable for paging."""
        return sorted(
            self.customers,
            key=lambda k: (-self.customers[k].total_overdue, self.who[k[0]][1], str(k[0]), k[1]),
        )

    def in_currency(self, currency: str) -> Buckets:
        return self.totals.get(currency) or Buckets()


def age(slices: Iterable[OpenSlice], today: dt.date) -> Aging:
    """Pure: the slices bucketed at `today`."""
    totals: dict[str, Buckets] = {}
    per: dict[tuple[uuid.UUID, str], Buckets] = {}
    who: dict[uuid.UUID, tuple[str | None, str]] = {}
    for sl in slices:
        b = bucket(days_overdue(sl.due_date, today))
        totals.setdefault(sl.currency, Buckets()).add(b, sl.amount, sl.count)
        per.setdefault((sl.customer_id, sl.currency), Buckets()).add(b, sl.amount, sl.count)
        who[sl.customer_id] = (sl.code, sl.name)
    return Aging(today=today, totals=totals, customers=per, who=who)


async def open_slices(s: AsyncSession) -> list[OpenSlice]:
    """One query: the open invoices summed per customer, currency and due date."""
    rows = await s.execute(
        select(
            Customer.id,
            Customer.code,
            Customer.name,
            Invoice.currency,
            Invoice.due_date,
            func.sum(Invoice.open_amount),
            func.count(),
        )
        .join(Customer, Customer.id == Invoice.customer_id)
        .where(Invoice.status.in_(OPEN_INVOICE), Invoice.open_amount > 0)
        .group_by(Customer.id, Customer.code, Customer.name, Invoice.currency, Invoice.due_date)
    )
    return [
        OpenSlice(cid, code, name, currency, due, Decimal(amount), int(count))
        for cid, code, name, currency, due, amount, count in rows
    ]


async def load_aging(s: AsyncSession, today: dt.date) -> Aging:
    return age(await open_slices(s), today)
