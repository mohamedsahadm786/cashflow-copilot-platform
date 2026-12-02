"""The AR dashboard (phase 4.6; BLUEPRINT 11.2 `GET /dashboard`, 20 "Dates, money").

    out = await build_dashboard(session, as_of=date(2026, 11, 10), now=datetime.now(UTC))

Everything is read in the caller's tenant transaction (RLS from the token), in **8 SQL
statements**, each one aggregate (no row-per-invoice or row-per-line transfer, no N+1):

1. AR, aging, top 10, DSO's AR: open invoices summed per customer, currency and due date
   (`metrics.aging`, shared with the MCP `aging_summary` tool);
2. DSO: invoiced (not cancelled, AED) in the 90 days ending on `as_of`;
3. cash application: credit lines with a value date in the 30 days ending on `as_of`, by
   outcome;
4. waiting for a person: one UNION ALL (proposals, reminder drafts, reply drafts,
   disputes, emails);
5. open tasks by kind and reason code (the inbox's `task_reason`);
6. disputes by status; 7. collection cases by status, step, paused reason;
8. e-invoice submissions by status, submitted in the 30 days ending on `as_of` (UAE days).

The pure parts (`dso`, `rate`, `classify_line`, `cash_split`, `task_counts`) are unit-tested
with hand-computed fixtures. Every block carries its definition and `as_of`, so a number on
screen can be traced to its rule. Money is `Decimal` → 2-decimal strings; rates are
1-decimal strings next to their counts (never a bare percentage).

**As-of vs live:** AR, aging and DSO use the **stored open amounts** at the as-of date
(days overdue are counted to `as_of`); the cash window and the e-invoice window end at
`as_of`; the queue blocks are the **live** state (what waits now; ages counted to `now`).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import Text, and_, cast, distinct, func, literal_column, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.collections.cadence import STEP_NAMES, Step
from cashflow.crm.holds import UAE
from cashflow.db.enums import (
    AllocationStatus,
    ArTaskKind,
    ArTaskStatus,
    BankLineStatus,
    Direction,
    DisputeStatus,
    EmailClassification,
    EmailStatus,
    InvoiceStatus,
    OutboundStatus,
)
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.cash import BankLine, PaymentAllocation
from cashflow.db.models.collections import CollectionCase
from cashflow.db.models.customers import ArTask, Invoice
from cashflow.db.models.einvoice import EInvoiceSubmission
from cashflow.db.models.mail import EmailMessage
from cashflow.db.models.search import Dispute
from cashflow.inbox import task_reason
from cashflow.llm.schemas import NOT_A_CUSTOMER_PAYMENT
from cashflow.metrics.aging import BUCKET_KEYS, BUCKET_LABELS, Aging, load_aging
from cashflow.metrics.aging import DEFINITION as AGING_DEFINITION
from cashflow.security.untrusted import data_text

CURRENCY = "AED"  # v1: one functional currency per tenant (BLUEPRINT 8.1)
DSO_DAYS = 90
CASH_DAYS = 30
EINVOICE_DAYS = 30
TOP_CUSTOMERS = 10
R1_METHOD = "rule:reference+amount+payer"  # BLUEPRINT 8.2 R1, the only rule ≥ the threshold
MANUAL_METHOD = "manual"
NAME_CHARS = 120
DSO_SOURCE = "https://corporatefinanceinstitute.com/resources/accounting/days-sales-outstanding/"

AR_DEFINITION = (
    "Total AR = open amounts of open invoices (status open or partially paid). Overdue AR = "
    "the part whose due date is before the as-of date (1 day or more past due)."
)
DSO_DEFINITION = (
    "DSO = (AR open at the as-of date ÷ amount invoiced in the 90 days ending on the as-of "
    "date) x 90. The standard period-end formula: accounts receivable ÷ credit sales x days "
    "in the period (CFI). Invoiced = invoice totals (VAT included, as the AR is), cancelled "
    "invoices left out; no invoices in the period → no DSO (never a division by zero)."
)
CASH_DEFINITION = (
    "Customer credit lines with a value date in the 30 days ending on the as-of date, by "
    "their current outcome. Auto-applied = applied with no person by rule R1 (invoice number "
    "+ exact amount + payer). Approved = a suggestion a person approved; matched by hand = a "
    "person's own match; waiting = a suggestion waiting for review; unmatched = no match yet. "
    "Credits our pipeline found are not customer payments (refunds, bank or loan money, "
    "internal transfers) are left out of the total. Rate = auto-applied ÷ total."
)
QUEUES_DEFINITION = (
    "Live state: what waits for a person now, with the age of the oldest item (hours since it "
    "was created); open tasks by kind and reason; disputes and collection cases by status."
)
EINVOICE_DEFINITION = (
    "E-invoice submissions to the ASP by their status (from the MLS: accepted = delivered to "
    "the buyer's side, never paid), submitted in the 30 days ending on the as-of date (UAE)."
)

CashOutcome = Literal[
    "auto_applied_r1",
    "auto_applied_other",
    "approved_suggestion",
    "matched_by_hand",
    "waiting_review",
    "unmatched",
    "not_yet_matched",
    "not_customer_payment",
]
WAITING = (BankLineStatus.REVIEW, BankLineStatus.APPROVED, BankLineStatus.REJECTED)
DISPUTE_WAITING = (DisputeStatus.RECOMMENDED, DisputeStatus.AWAITING_CONTROLLER)

# ---------------------------------------------------------------- output models


class DashCount(BaseModel):
    count: int
    pct: str | None  # 1 decimal, of the block's total; None when the total is 0


class DashAr(BaseModel):
    definition: str
    as_of: dt.date
    currency: str
    total_open: str
    open_count: int
    overdue: str
    overdue_count: int


class DashDso(BaseModel):
    definition: str
    source: str
    as_of: dt.date
    currency: str
    days: str | None  # 1 decimal
    reason: str | None  # why there is no DSO
    ar_open: str
    invoiced: str
    invoiced_count: int
    period_days: int
    window_from: dt.date
    window_to: dt.date


class DashBucket(BaseModel):
    key: str  # current | days_1_30 | days_31_60 | days_61_90 | days_over_90
    label: str
    amount: str
    count: int


class DashCustomerAging(BaseModel):
    customer_id: uuid.UUID
    code: str | None
    name: str  # customer-controlled: capped, invisible characters shown
    overdue: str
    overdue_count: int
    over_90: str
    total_open: str


class DashAging(BaseModel):
    definition: str
    as_of: dt.date
    currency: str
    buckets: list[DashBucket]
    total: str
    total_count: int
    top_overdue: list[DashCustomerAging]  # at most 10, most overdue first
    other_currencies: list[str]  # open invoices in another currency: not in these figures


class DashCash(BaseModel):
    definition: str
    label: str
    as_of: dt.date
    window_from: dt.date
    window_to: dt.date
    total: int  # the rate's denominator (customer credit lines)
    auto_applied_r1: DashCount
    auto_applied_other: DashCount
    approved_suggestion: DashCount
    matched_by_hand: DashCount
    waiting_review: DashCount
    unmatched: DashCount
    not_yet_matched: DashCount
    excluded_not_customer: int  # outside the total
    auto_apply_rate: str | None  # = auto_applied_r1.pct
    reason: str | None  # why there is no rate


class DashQueueItem(BaseModel):
    kind: str  # payment_proposals | reminder_drafts | reply_drafts | disputes | emails
    label: str
    count: int
    oldest_hours: int | None


class DashTaskCount(BaseModel):
    kind: str
    reason: str
    count: int
    oldest_hours: int | None


class DashStatusCount(BaseModel):
    status: str
    count: int


class DashCaseCount(BaseModel):
    status: str
    step: int | None
    step_name: str | None
    paused_reason: str | None
    count: int


class DashEinvoice(BaseModel):
    definition: str
    as_of: dt.date
    window_from: dt.date
    window_to: dt.date
    by_status: list[DashStatusCount]
    total: int


class DashQueues(BaseModel):
    definition: str
    as_of: dt.date
    now: dt.datetime
    waiting: list[DashQueueItem]
    tasks: list[DashTaskCount]
    tasks_total: int
    disputes: list[DashStatusCount]
    collections: list[DashCaseCount]
    einvoice: DashEinvoice


class DashboardOut(BaseModel):
    as_of: dt.date
    currency: str
    ar: DashAr
    dso: DashDso
    aging: DashAging
    cash: DashCash
    queues: DashQueues


# ---------------------------------------------------------------- pure parts


def money(x: Decimal) -> str:
    return f"{x.quantize(Decimal('0.01'), ROUND_HALF_UP)}"


def one_decimal(x: Decimal) -> str:
    return f"{x.quantize(Decimal('0.1'), ROUND_HALF_UP)}"


def window(as_of: dt.date, days: int) -> tuple[dt.date, dt.date]:
    """The `days` calendar days ending on `as_of`, both ends included."""
    return as_of - dt.timedelta(days=days - 1), as_of


def dso(ar_open: Decimal, invoiced: Decimal, days: int = DSO_DAYS) -> tuple[str | None, str | None]:
    """(DSO days with 1 decimal, None) or (None, why)."""
    if invoiced <= 0:
        return None, f"No invoices issued in the {days} days to the as-of date: DSO is undefined."
    return one_decimal(ar_open / invoiced * days), None


def rate(part: int, total: int) -> str | None:
    """`part` of `total` in percent, 1 decimal; None for an empty total."""
    if total <= 0:
        return None
    return one_decimal(Decimal(part) * 100 / Decimal(total))


def classify_line(
    status: BankLineStatus, r1: bool, manual: bool, not_customer: bool
) -> CashOutcome | None:
    """One customer credit line's outcome (None: not a line the block counts)."""
    if status is BankLineStatus.UNMATCHED:
        return "not_customer_payment" if not_customer else "unmatched"
    if status is BankLineStatus.AUTO_APPLIED:
        return "auto_applied_r1" if r1 else "auto_applied_other"
    if status is BankLineStatus.APPLIED:
        return "matched_by_hand" if manual else "approved_suggestion"
    if status in WAITING:
        return "waiting_review"
    if status in (BankLineStatus.NEW, BankLineStatus.MATCHING):
        return "not_yet_matched"
    return None  # ignored (debits; never a credit)


@dataclass(frozen=True, slots=True)
class LineGroup:
    status: BankLineStatus
    r1: bool
    manual: bool
    not_customer: bool
    count: int


def cash_split(groups: Iterable[LineGroup], as_of: dt.date, days: int = CASH_DAYS) -> DashCash:
    counts: dict[CashOutcome, int] = {}
    for g in groups:
        outcome = classify_line(g.status, g.r1, g.manual, g.not_customer)
        if outcome is not None:
            counts[outcome] = counts.get(outcome, 0) + g.count
    excluded = counts.pop("not_customer_payment", 0)
    total = sum(counts.values())

    def c(k: CashOutcome) -> DashCount:
        n = counts.get(k, 0)
        return DashCount(count=n, pct=rate(n, total))

    frm, to = window(as_of, days)
    auto = c("auto_applied_r1")
    return DashCash(
        definition=CASH_DEFINITION,
        label=f"auto-apply rate (last {days} days)",
        as_of=as_of,
        window_from=frm,
        window_to=to,
        total=total,
        auto_applied_r1=auto,
        auto_applied_other=c("auto_applied_other"),
        approved_suggestion=c("approved_suggestion"),
        matched_by_hand=c("matched_by_hand"),
        waiting_review=c("waiting_review"),
        unmatched=c("unmatched"),
        not_yet_matched=c("not_yet_matched"),
        excluded_not_customer=excluded,
        auto_apply_rate=auto.pct,
        reason=None if total else f"No customer payments with a value date in the {days} days.",
    )


def hours_since(oldest: dt.datetime | None, now: dt.datetime) -> int | None:
    if oldest is None:
        return None
    return max(0, int((now - oldest).total_seconds() // 3600))


@dataclass(frozen=True, slots=True)
class TaskGroup:
    kind: str
    reason: str | None  # `details.reason` as stored (a code, a sentence, or none)
    above_limit_shape: bool  # details carry `subject_type` and `amount` (the 1.4b task)
    count: int
    oldest: dt.datetime | None


def task_counts(groups: Iterable[TaskGroup], now: dt.datetime) -> list[DashTaskCount]:
    """Open tasks by (kind, the inbox's reason code), most first."""
    acc: dict[tuple[str, str], tuple[int, dt.datetime | None]] = {}
    for g in groups:
        details: dict[str, object] = {} if g.reason is None else {"reason": g.reason}
        if g.above_limit_shape:
            details |= {"subject_type": "", "amount": ""}
        key = (g.kind, task_reason(g.kind, details))
        n, oldest = acc.get(key, (0, None))
        if g.oldest is not None and (oldest is None or g.oldest < oldest):
            oldest = g.oldest
        acc[key] = (n + g.count, oldest)
    return [
        DashTaskCount(kind=k, reason=r, count=n, oldest_hours=hours_since(o, now))
        for (k, r), (n, o) in sorted(acc.items(), key=lambda kv: (-kv[1][0], kv[0]))
    ]


def ar_block(result: Aging, as_of: dt.date) -> DashAr:
    b = result.in_currency(CURRENCY)
    return DashAr(
        definition=AR_DEFINITION,
        as_of=as_of,
        currency=CURRENCY,
        total_open=money(b.total_open),
        open_count=b.open_count,
        overdue=money(b.total_overdue),
        overdue_count=b.overdue_count,
    )


def aging_block(result: Aging, as_of: dt.date) -> DashAging:
    b = result.in_currency(CURRENCY)
    top = [k for k in result.most_overdue() if k[1] == CURRENCY]
    top = [k for k in top if result.customers[k].total_overdue > 0][:TOP_CUSTOMERS]
    rows = []
    for cid, cur in top:
        cb = result.customers[(cid, cur)]
        code, name = result.who[cid]
        rows.append(
            DashCustomerAging(
                customer_id=cid,
                code=data_text(code, 50),
                name=data_text(name, NAME_CHARS) or "(no name)",
                overdue=money(cb.total_overdue),
                overdue_count=cb.overdue_count,
                over_90=money(cb.amounts[4]),
                total_open=money(cb.total_open),
            )
        )
    return DashAging(
        definition=AGING_DEFINITION,
        as_of=as_of,
        currency=CURRENCY,
        buckets=[
            DashBucket(key=k, label=lbl, amount=money(b.amounts[i]), count=b.counts[i])
            for i, (k, lbl) in enumerate(zip(BUCKET_KEYS, BUCKET_LABELS, strict=True))
        ],
        total=money(b.total_open),
        total_count=b.open_count,
        top_overdue=rows,
        other_currencies=sorted(c for c in result.totals if c != CURRENCY),
    )


def dso_block(ar_open: Decimal, invoiced: Decimal, count: int, as_of: dt.date) -> DashDso:
    days, reason = dso(ar_open, invoiced)
    frm, to = window(as_of, DSO_DAYS)
    return DashDso(
        definition=DSO_DEFINITION,
        source=DSO_SOURCE,
        as_of=as_of,
        currency=CURRENCY,
        days=days,
        reason=reason,
        ar_open=money(ar_open),
        invoiced=money(invoiced),
        invoiced_count=count,
        period_days=DSO_DAYS,
        window_from=frm,
        window_to=to,
    )


def uae_bounds(frm: dt.date, to: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """[start of `frm`, start of the day after `to`) in UAE time, as aware datetimes."""
    start = dt.datetime.combine(frm, dt.time(0), tzinfo=UAE)
    end = dt.datetime.combine(to + dt.timedelta(days=1), dt.time(0), tzinfo=UAE)
    return start, end


# ---------------------------------------------------------------- queries


async def _invoiced(s: AsyncSession, as_of: dt.date) -> tuple[Decimal, int]:
    frm, to = window(as_of, DSO_DAYS)
    total, count = (
        await s.execute(
            select(func.coalesce(func.sum(Invoice.total_amount), 0), func.count()).where(
                Invoice.issue_date.between(frm, to),
                Invoice.status != InvoiceStatus.CANCELLED,
                Invoice.currency == CURRENCY,
            )
        )
    ).one()
    return Decimal(total), int(count)


async def _cash_groups(s: AsyncSession, as_of: dt.date) -> list[LineGroup]:
    frm, to = window(as_of, CASH_DAYS)

    def applied(method: str) -> Any:
        return (
            select(PaymentAllocation.id)
            .where(
                PaymentAllocation.bank_line_id == BankLine.id,
                PaymentAllocation.status == AllocationStatus.APPLIED,
                PaymentAllocation.method == method,
            )
            .exists()
        )

    not_customer_lines = select(ArTask.details["bank_line_id"].astext).where(
        ArTask.kind == ArTaskKind.UNMATCHED_CASH,
        ArTask.details["payment_kind"].astext.in_(sorted(NOT_A_CUSTOMER_PAYMENT)),
    )
    per_line = (
        select(
            BankLine.status.label("status"),
            applied(R1_METHOD).label("r1"),
            applied(MANUAL_METHOD).label("manual"),
            cast(BankLine.id, Text).in_(not_customer_lines).label("not_customer"),
        )
        .where(
            BankLine.direction == Direction.CREDIT,
            BankLine.currency == CURRENCY,
            BankLine.value_date.between(frm, to),
        )
        .subquery()
    )
    rows = await s.execute(
        select(
            per_line.c.status,
            per_line.c.r1,
            per_line.c.manual,
            per_line.c.not_customer,
            func.count(),
        ).group_by(per_line.c.status, per_line.c.r1, per_line.c.manual, per_line.c.not_customer)
    )
    return [
        LineGroup(BankLineStatus(st), bool(r1), bool(man), bool(nc), int(n))
        for st, r1, man, nc, n in rows
    ]


WAITING_LABELS = {
    "payment_proposals": "Payment matches waiting for approval",
    "reminder_drafts": "Reminder drafts waiting for approval",
    "reply_drafts": "Dispute replies waiting for approval",
    "disputes": "Dispute recommendations waiting for a decision",
    "emails": "Emails that need a person",
}


async def _waiting(s: AsyncSession, now: dt.datetime) -> list[DashQueueItem]:
    def kind(name: str) -> Any:
        return literal_column(f"'{name}'", Text).label("kind")  # fixed names, no parameter

    parts = [
        select(
            kind("payment_proposals"),
            func.count(distinct(PaymentAllocation.proposal_id)).label("n"),
            func.min(PaymentAllocation.created_at).label("oldest"),
        ).where(
            PaymentAllocation.status.in_(
                (AllocationStatus.PENDING_REVIEW, AllocationStatus.AWAITING_CONTROLLER)
            )
        ),
        select(
            kind("reminder_drafts"),
            func.count().label("n"),
            func.min(OutboundMessage.created_at).label("oldest"),
        ).where(
            OutboundMessage.status == OutboundStatus.DRAFT,
            OutboundMessage.collection_case_id.is_not(None),
        ),
        select(
            kind("reply_drafts"),
            func.count().label("n"),
            func.min(OutboundMessage.created_at).label("oldest"),
        ).where(
            OutboundMessage.status == OutboundStatus.DRAFT,
            OutboundMessage.collection_case_id.is_(None),
        ),
        select(
            kind("disputes"), func.count().label("n"), func.min(Dispute.created_at).label("oldest")
        ).where(Dispute.status.in_(DISPUTE_WAITING)),
        select(
            kind("emails"),
            func.count().label("n"),
            func.min(EmailMessage.created_at).label("oldest"),
        ).where(
            or_(
                EmailMessage.status == EmailStatus.NEEDS_REVIEW,
                and_(
                    EmailMessage.status == EmailStatus.CLASSIFIED,
                    EmailMessage.classification == EmailClassification.SPAM,
                ),
            )
        ),
    ]
    rows = {k: (int(n), o) for k, n, o in await s.execute(union_all(*parts))}
    return [
        DashQueueItem(
            kind=k,
            label=label,
            count=rows.get(k, (0, None))[0],
            oldest_hours=hours_since(rows.get(k, (0, None))[1], now),
        )
        for k, label in WAITING_LABELS.items()
    ]


async def _task_groups(s: AsyncSession) -> list[TaskGroup]:
    inner = (
        select(
            ArTask.kind.label("kind"),
            ArTask.details["reason"].astext.label("reason"),
            and_(
                ArTask.details.has_key("subject_type"),
                ArTask.details.has_key("amount"),
            ).label("above_limit"),
            ArTask.created_at.label("created_at"),
        )
        .where(ArTask.status == ArTaskStatus.OPEN)
        .subquery()
    )
    rows = await s.execute(
        select(
            inner.c.kind,
            inner.c.reason,
            inner.c.above_limit,
            func.count(),
            func.min(inner.c.created_at),
        ).group_by(inner.c.kind, inner.c.reason, inner.c.above_limit)
    )
    return [
        TaskGroup(str(ArTaskKind(k).value), reason, bool(above), int(n), oldest)
        for k, reason, above, n, oldest in rows
    ]


def _status_counts(rows: Iterable[Sequence[Any]]) -> list[DashStatusCount]:
    out = [DashStatusCount(status=st.value, count=int(n)) for st, n in rows]
    return sorted(out, key=lambda r: (-r.count, r.status))


async def _disputes(s: AsyncSession) -> list[DashStatusCount]:
    rows = await s.execute(select(Dispute.status, func.count()).group_by(Dispute.status))
    return _status_counts(rows.all())


async def _cases(s: AsyncSession) -> list[DashCaseCount]:
    rows = await s.execute(
        select(
            CollectionCase.status,
            CollectionCase.step,
            CollectionCase.paused_reason,
            func.count(),
        ).group_by(CollectionCase.status, CollectionCase.step, CollectionCase.paused_reason)
    )
    out = [
        DashCaseCount(
            status=st.value,
            step=step,
            step_name=None if step is None else STEP_NAMES[Step(step)],
            paused_reason=None if paused is None else paused.value,
            count=int(n),
        )
        for st, step, paused, n in rows
    ]
    return sorted(
        out, key=lambda r: (r.status, -1 if r.step is None else r.step, r.paused_reason or "")
    )


async def _einvoice(s: AsyncSession, as_of: dt.date) -> DashEinvoice:
    frm, to = window(as_of, EINVOICE_DAYS)
    start, end = uae_bounds(frm, to)
    rows = await s.execute(
        select(EInvoiceSubmission.status, func.count())
        .where(EInvoiceSubmission.submitted_at >= start, EInvoiceSubmission.submitted_at < end)
        .group_by(EInvoiceSubmission.status)
    )
    counts = _status_counts(rows.all())
    return DashEinvoice(
        definition=EINVOICE_DEFINITION,
        as_of=as_of,
        window_from=frm,
        window_to=to,
        by_status=counts,
        total=sum(c.count for c in counts),
    )


async def build_dashboard(s: AsyncSession, as_of: dt.date, now: dt.datetime) -> DashboardOut:
    """The whole dashboard, 8 statements, in the caller's tenant transaction."""
    result = await load_aging(s, as_of)  # 1
    invoiced, invoiced_count = await _invoiced(s, as_of)  # 2
    cash = cash_split(await _cash_groups(s, as_of), as_of)  # 3
    waiting = await _waiting(s, now)  # 4
    tasks = task_counts(await _task_groups(s), now)  # 5
    disputes = await _disputes(s)  # 6
    cases = await _cases(s)  # 7
    einvoice = await _einvoice(s, as_of)  # 8
    ar = ar_block(result, as_of)
    return DashboardOut(
        as_of=as_of,
        currency=CURRENCY,
        ar=ar,
        dso=dso_block(result.in_currency(CURRENCY).total_open, invoiced, invoiced_count, as_of),
        aging=aging_block(result, as_of),
        cash=cash,
        queues=DashQueues(
            definition=QUEUES_DEFINITION,
            as_of=as_of,
            now=now,
            waiting=waiting,
            tasks=tasks,
            tasks_total=sum(t.count for t in tasks),
            disputes=disputes,
            collections=cases,
            einvoice=einvoice,
        ),
    )
