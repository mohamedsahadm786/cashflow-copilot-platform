"""What the MCP read tools answer (4.4, ADR-030): plain reads in the caller's tenant
transaction (RLS from the token's tenant), shaped as small Pydantic models.

Rules for every answer:
- **amounts are strings with their currency** (`{"amount": "24085.00", "currency": "AED"}`):
  no float ever reaches the assistant;
- **no email text, ever**: disputes and cases are described by their fields (ADR-008: an
  assistant sees validated fields only); no dispute notes, no recommendation text;
- **customer-controlled strings** (customer names and aliases from the ERP, CRM deal and
  owner names, the ASP's rejection text) go through `data_text` (length-capped, invisible
  bidi/zero-width characters shown as `[U+202E]`, control characters removed);
- lists are **paginated** (`limit` ≤ 50, an opaque `cursor`), newest or most urgent first;
- a customer is found by code, name or alias; several matches answer `ambiguous` with the
  candidates (never a guess), and nothing outside the tenant can match (RLS).
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.collections.cadence import STEP_NAMES, Step, days_overdue
from cashflow.collections.case import DISPUTE_CLOSED, OPEN_INVOICE, uae_date
from cashflow.crm.holds import is_on_sales_hold
from cashflow.db.enums import CollectionStatus
from cashflow.db.models.collections import CollectionCase
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.einvoice import EInvoiceSubmission
from cashflow.db.models.search import Dispute
from cashflow.einvoice.service import latest_by_invoice
from cashflow.security.untrusted import data_text

NAME_CHARS = 120  # a customer's or a deal's name
TEXT_CHARS = 200  # an ASP's rejection reason
MAX_LIMIT = 50
DEFAULT_LIMIT = 20
MAX_CANDIDATES = 10
MAX_QUERY = 100
MAX_OFFSET = 10_000

# ---------------------------------------------------------------- output models


class McpMoney(BaseModel):
    amount: str  # 2 decimals, a string: never a float
    currency: str


class McpCustomerRef(BaseModel):
    code: str | None
    name: str  # customer-controlled: capped, invisible characters shown


class McpCaseLine(BaseModel):
    status: str
    step: int | None
    step_name: str | None
    paused_reason: str | None
    next_action_on: dt.date | None


class McpInvoiceLine(BaseModel):
    number: str
    customer: McpCustomerRef
    issue_date: dt.date
    due_date: dt.date
    days_overdue: int  # negative: days until due
    open: McpMoney
    total: McpMoney
    status: str
    einvoice_status: str | None  # accepted ≠ paid (4.3)
    einvoice_reason_code: str | None
    collection_case: McpCaseLine | None
    open_disputes: list[str]  # dispute refs


class McpAgingRow(BaseModel):
    customer: McpCustomerRef | None  # None on the total rows
    currency: str
    current: str  # not yet due
    days_1_30: str
    days_31_60: str
    days_61_90: str
    days_over_90: str
    total_open: str
    total_overdue: str


class McpAging(BaseModel):
    as_of: dt.date
    group_by: Literal["total", "customer"]
    totals: list[McpAgingRow]  # one per currency
    customers: list[McpAgingRow]  # group_by=customer: one per customer and currency (a page)
    next_cursor: str | None


class McpDisputeLine(BaseModel):
    ref: str
    status: str
    claim_type: str
    claimed: McpMoney | None
    invoice_number: str | None
    opened_on: dt.date


class McpSalesHold(BaseModel):
    deal_name: str  # from the CRM: capped, invisible characters shown
    amount: McpMoney
    close_date: dt.date
    confirm_with: str | None  # the account owner, "confirm with <owner>"


class McpCustomerOverview(BaseModel):
    match: Literal["found", "ambiguous", "not_found"]
    candidates: list[McpCustomerRef]  # ambiguous: "which one?"
    customer: McpCustomerRef | None
    as_of: dt.date
    open_total: list[McpMoney]
    overdue_total: list[McpMoney]
    open_invoice_count: int
    invoices: list[McpInvoiceLine]  # open invoices, most overdue first (a page)
    next_cursor: str | None
    open_disputes: list[McpDisputeLine]
    sales_hold: McpSalesHold | None


class McpInvoiceFound(BaseModel):
    found: bool
    invoice: McpInvoiceLine | None
    einvoice_reason: str | None  # the ASP's text: capped, invisible characters shown


class McpDisputeFound(BaseModel):
    found: bool
    ref: str | None
    status: str | None
    claim_type: str | None
    customer: McpCustomerRef | None
    invoice_number: str | None
    claimed: McpMoney | None
    recommended: McpMoney | None
    resolved: McpMoney | None
    outcome: str | None
    opened_on: dt.date | None
    resolved_on: dt.date | None


class McpCaseRow(BaseModel):
    invoice_number: str
    customer: McpCustomerRef
    status: str
    step: int | None
    step_name: str | None
    paused_reason: str | None
    next_action_on: dt.date | None
    last_sent_on: dt.date | None
    open: McpMoney
    days_overdue: int


class McpCases(BaseModel):
    as_of: dt.date
    status: str | None
    cases: list[McpCaseRow]
    next_cursor: str | None


# ---------------------------------------------------------------- helpers


class BadArgument(ValueError):
    """An argument the assistant can fix (a tool execution error, not a protocol error)."""


def money(amount: Decimal, currency: str) -> McpMoney:
    return McpMoney(amount=f"{amount:.2f}", currency=currency)


def customer_ref(c: Customer) -> McpCustomerRef:
    return McpCustomerRef(
        code=data_text(c.code, 50), name=data_text(c.name, NAME_CHARS) or "(no name)"
    )


def clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    if not 1 <= limit <= MAX_LIMIT:
        raise BadArgument(f"limit must be between 1 and {MAX_LIMIT}")
    return limit


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    """The opaque cursor → an offset (a bad one is the assistant's to fix, not a crash)."""
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        kind, _, value = raw.partition(":")
        offset = int(value)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise BadArgument("cursor is not one this server gave") from None
    if kind != "o" or not 0 <= offset <= MAX_OFFSET:
        raise BadArgument("cursor is not one this server gave")
    return offset


def _next(offset: int, limit: int, total: int) -> str | None:
    return encode_cursor(offset + limit) if offset + limit < total else None


def _like(q: str) -> str:
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def clean_query(value: str, what: str) -> str:
    q = " ".join(value.split())
    if not q:
        raise BadArgument(f"{what} is empty")
    if len(q) > MAX_QUERY:
        raise BadArgument(f"{what} is longer than {MAX_QUERY} characters")
    return q


# ---------------------------------------------------------------- customers


async def find_customers(s: AsyncSession, query: str) -> list[Customer]:
    """Code or exact name first, then an exact alias, then a part of a name or alias. One row
    = found; several = ambiguous (the caller lists them); none = not found. RLS keeps every
    step inside the token's tenant."""
    q = clean_query(query, "customer")
    low = q.lower()
    exact = (
        await s.scalars(
            select(Customer)
            .where(or_(func.lower(Customer.code) == low, func.lower(Customer.name) == low))
            .order_by(Customer.name, Customer.id)
        )
    ).all()
    if exact:
        return list(exact)
    pattern = _like(q)
    partial = (
        await s.scalars(
            select(Customer)
            .where(
                or_(
                    Customer.name.ilike(pattern, escape="\\"),
                    func.array_to_string(Customer.aliases, " | ").ilike(pattern, escape="\\"),
                )
            )
            .order_by(Customer.name, Customer.id)
            .limit(MAX_LIMIT)
        )
    ).all()
    by_alias = [c for c in partial if any(a.lower() == low for a in c.aliases or [])]
    return list(by_alias or partial)


# ---------------------------------------------------------------- invoices


async def _cases(s: AsyncSession, invoice_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, McpCaseLine]:
    if not invoice_ids:
        return {}
    rows = await s.scalars(select(CollectionCase).where(CollectionCase.invoice_id.in_(invoice_ids)))
    return {c.invoice_id: case_line(c) for c in rows}


def case_line(c: CollectionCase) -> McpCaseLine:
    return McpCaseLine(
        status=c.status.value,
        step=c.step,
        step_name=None if c.step is None else STEP_NAMES[Step(c.step)],
        paused_reason=None if c.paused_reason is None else c.paused_reason.value,
        next_action_on=c.next_action_on,
    )


async def _open_disputes(
    s: AsyncSession, invoice_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    out: dict[uuid.UUID, list[str]] = defaultdict(list)
    if not invoice_ids:
        return out
    rows = await s.execute(
        select(Dispute.invoice_id, Dispute.ref)
        .where(Dispute.invoice_id.in_(invoice_ids), Dispute.status.not_in(DISPUTE_CLOSED))
        .order_by(Dispute.opened_on, Dispute.ref)
    )
    for invoice_id, ref in rows:
        if invoice_id is not None:
            out[invoice_id].append(data_text(ref, 50) or ref)
    return out


async def invoice_lines(
    s: AsyncSession, rows: Iterable[tuple[Invoice, Customer]], today: dt.date
) -> list[McpInvoiceLine]:
    pairs = list(rows)
    ids = [inv.id for inv, _ in pairs]
    einv = await latest_by_invoice(s, ids)
    cases = await _cases(s, ids)
    disputes = await _open_disputes(s, ids)
    out: list[McpInvoiceLine] = []
    for inv, cust in pairs:
        e = einv.get(inv.id)
        out.append(
            McpInvoiceLine(
                number=inv.number,
                customer=customer_ref(cust),
                issue_date=inv.issue_date,
                due_date=inv.due_date,
                days_overdue=days_overdue(inv.due_date, today),
                open=money(inv.open_amount, inv.currency),
                total=money(inv.total_amount, inv.currency),
                status=inv.status.value,
                einvoice_status=None if e is None else e.status.value,
                einvoice_reason_code=None if e is None else e.reason_code,
                collection_case=cases.get(inv.id),
                open_disputes=disputes.get(inv.id, []),
            )
        )
    return out


async def find_invoice(s: AsyncSession, number: str, today: dt.date) -> McpInvoiceFound:
    q = clean_query(number, "invoice number")
    row = (
        await s.execute(
            select(Invoice, Customer)
            .join(Customer, Customer.id == Invoice.customer_id)
            .where(func.upper(Invoice.number) == q.upper())
            .limit(1)
        )
    ).one_or_none()
    if row is None:
        return McpInvoiceFound(found=False, invoice=None, einvoice_reason=None)
    inv, cust = row
    (line,) = await invoice_lines(s, [(inv, cust)], today)
    reason = None
    if line.einvoice_status == "rejected":
        reason = await s.scalar(
            select(EInvoiceSubmission.reason_text)
            .where(EInvoiceSubmission.invoice_id == inv.id)
            .order_by(EInvoiceSubmission.created_at.desc(), EInvoiceSubmission.id.desc())
            .limit(1)
        )
    return McpInvoiceFound(found=True, invoice=line, einvoice_reason=data_text(reason, TEXT_CHARS))


# ---------------------------------------------------------------- aging


def _bucket(days: int) -> int:
    """0 current, 1: 1-30, 2: 31-60, 3: 61-90, 4: over 90."""
    if days <= 0:
        return 0
    if days <= 30:
        return 1
    if days <= 60:
        return 2
    if days <= 90:
        return 3
    return 4


def _aging_row(customer: McpCustomerRef | None, currency: str, b: list[Decimal]) -> McpAgingRow:
    def f(x: Decimal) -> str:
        return f"{x:.2f}"

    return McpAgingRow(
        customer=customer,
        currency=currency,
        current=f(b[0]),
        days_1_30=f(b[1]),
        days_31_60=f(b[2]),
        days_61_90=f(b[3]),
        days_over_90=f(b[4]),
        total_open=f(sum(b, Decimal(0))),
        total_overdue=f(sum(b[1:], Decimal(0))),
    )


async def aging(
    s: AsyncSession,
    today: dt.date,
    group_by: Literal["total", "customer"],
    limit: int | None,
    cursor: str | None,
) -> McpAging:
    size, offset = clamp_limit(limit), decode_cursor(cursor)
    rows = (
        await s.execute(
            select(Invoice, Customer)
            .join(Customer, Customer.id == Invoice.customer_id)
            .where(Invoice.status.in_(OPEN_INVOICE), Invoice.open_amount > 0)
        )
    ).all()
    totals: dict[str, list[Decimal]] = {}
    per: dict[tuple[uuid.UUID, str], list[Decimal]] = {}
    who: dict[uuid.UUID, Customer] = {}
    for inv, cust in rows:
        b = _bucket(days_overdue(inv.due_date, today))
        totals.setdefault(inv.currency, [Decimal(0)] * 5)[b] += inv.open_amount
        per.setdefault((cust.id, inv.currency), [Decimal(0)] * 5)[b] += inv.open_amount
        who[cust.id] = cust
    customers: list[McpAgingRow] = []
    next_cursor = None
    if group_by == "customer":
        # Most overdue first (what a controller looks at), then the name.
        keys = sorted(
            per,
            key=lambda k: (-sum(per[k][1:], Decimal(0)), who[k[0]].name, str(k[0]), k[1]),
        )
        page = keys[offset : offset + size]
        customers = [_aging_row(customer_ref(who[cid]), cur, per[(cid, cur)]) for cid, cur in page]
        next_cursor = _next(offset, size, len(keys))
    return McpAging(
        as_of=today,
        group_by=group_by,
        totals=[_aging_row(None, cur, b) for cur, b in sorted(totals.items())],
        customers=customers,
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------- one customer


def _sum_by_currency(items: Iterable[tuple[str, Decimal]]) -> list[McpMoney]:
    acc: dict[str, Decimal] = defaultdict(Decimal)
    for currency, amount in items:
        acc[currency] += amount
    return [money(v, k) for k, v in sorted(acc.items())]


async def customer_overview(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    query: str,
    today: dt.date,
    limit: int | None,
    cursor: str | None,
) -> McpCustomerOverview:
    size, offset = clamp_limit(limit), decode_cursor(cursor)
    found = await find_customers(s, query)
    empty = McpCustomerOverview(
        match="not_found",
        candidates=[],
        customer=None,
        as_of=today,
        open_total=[],
        overdue_total=[],
        open_invoice_count=0,
        invoices=[],
        next_cursor=None,
        open_disputes=[],
        sales_hold=None,
    )
    if not found:
        return empty
    if len(found) > 1:
        return empty.model_copy(
            update={
                "match": "ambiguous",
                "candidates": [customer_ref(c) for c in found[:MAX_CANDIDATES]],
            }
        )
    cust = found[0]
    invoices = (
        await s.scalars(
            select(Invoice)
            .where(
                Invoice.customer_id == cust.id,
                Invoice.status.in_(OPEN_INVOICE),
                Invoice.open_amount > 0,
            )
            .order_by(Invoice.due_date, Invoice.number)
        )
    ).all()
    page = invoices[offset : offset + size]
    lines = await invoice_lines(s, [(i, cust) for i in page], today)
    disputes = (
        await s.execute(
            select(Dispute, Invoice.number)
            .outerjoin(Invoice, Invoice.id == Dispute.invoice_id)
            .where(Dispute.customer_id == cust.id, Dispute.status.not_in(DISPUTE_CLOSED))
            .order_by(Dispute.opened_on.desc(), Dispute.ref)
            .limit(MAX_LIMIT)
        )
    ).all()
    hold = await is_on_sales_hold(s, tenant_id, cust.id)
    return McpCustomerOverview(
        match="found",
        candidates=[],
        customer=customer_ref(cust),
        as_of=today,
        open_total=_sum_by_currency((i.currency, i.open_amount) for i in invoices),
        overdue_total=_sum_by_currency(
            (i.currency, i.open_amount) for i in invoices if days_overdue(i.due_date, today) > 0
        ),
        open_invoice_count=len(invoices),
        invoices=lines,
        next_cursor=_next(offset, size, len(invoices)),
        open_disputes=[dispute_line(d, number) for d, number in disputes],
        sales_hold=None
        if hold is None
        else McpSalesHold(
            deal_name=data_text(hold.opportunity_name, NAME_CHARS) or "(no name)",
            amount=money(hold.amount, hold.currency),
            close_date=hold.close_date,
            confirm_with=data_text(hold.owner_name, NAME_CHARS),
        ),
    )


def dispute_line(d: Dispute, invoice_number: str | None) -> McpDisputeLine:
    return McpDisputeLine(
        ref=d.ref,
        status=d.status.value,
        claim_type=d.claim_type.value,
        claimed=None if d.claimed_amount is None else money(d.claimed_amount, "AED"),
        invoice_number=invoice_number,
        opened_on=d.opened_on,
    )


# ---------------------------------------------------------------- disputes, cases


async def dispute_status(s: AsyncSession, ref: str) -> McpDisputeFound:
    q = clean_query(ref, "dispute reference")
    row = (
        await s.execute(
            select(Dispute, Customer, Invoice)
            .join(Customer, Customer.id == Dispute.customer_id)
            .outerjoin(Invoice, Invoice.id == Dispute.invoice_id)
            .where(func.upper(Dispute.ref) == q.upper())
            .limit(1)
        )
    ).one_or_none()
    if row is None:
        return McpDisputeFound(
            found=False,
            ref=None,
            status=None,
            claim_type=None,
            customer=None,
            invoice_number=None,
            claimed=None,
            recommended=None,
            resolved=None,
            outcome=None,
            opened_on=None,
            resolved_on=None,
        )
    d, cust, inv = row
    currency = inv.currency if inv is not None else "AED"
    return McpDisputeFound(
        found=True,
        ref=d.ref,
        status=d.status.value,
        claim_type=d.claim_type.value,
        customer=customer_ref(cust),
        invoice_number=None if inv is None else inv.number,
        claimed=None if d.claimed_amount is None else money(d.claimed_amount, currency),
        recommended=None if d.recommended_amount is None else money(d.recommended_amount, currency),
        resolved=None if d.resolved_amount is None else money(d.resolved_amount, currency),
        outcome=None if d.outcome is None else d.outcome.value,
        opened_on=d.opened_on,
        resolved_on=d.resolved_on,
    )


async def collection_cases(
    s: AsyncSession,
    today: dt.date,
    status: CollectionStatus | None,
    limit: int | None,
    cursor: str | None,
) -> McpCases:
    size, offset = clamp_limit(limit), decode_cursor(cursor)
    where = [] if status is None else [CollectionCase.status == status]
    total = await s.scalar(select(func.count()).select_from(CollectionCase).where(*where)) or 0
    rows = (
        await s.execute(
            select(CollectionCase, Invoice, Customer)
            .join(Invoice, Invoice.id == CollectionCase.invoice_id)
            .join(Customer, Customer.id == CollectionCase.customer_id)
            .where(*where)
            # A person's attention first (a draft waiting), then the most overdue.
            .order_by(
                (CollectionCase.status != CollectionStatus.WAITING_APPROVAL),
                Invoice.due_date,
                Invoice.number,
            )
            .offset(offset)
            .limit(size)
        )
    ).all()
    return McpCases(
        as_of=today,
        status=None if status is None else status.value,
        cases=[
            McpCaseRow(
                invoice_number=inv.number,
                customer=customer_ref(cust),
                status=c.status.value,
                step=c.step,
                step_name=None if c.step is None else STEP_NAMES[Step(c.step)],
                paused_reason=None if c.paused_reason is None else c.paused_reason.value,
                next_action_on=c.next_action_on,
                last_sent_on=uae_date(c.last_sent_at),
                open=money(inv.open_amount, inv.currency),
                days_overdue=days_overdue(inv.due_date, today),
            )
            for c, inv, cust in rows
        ],
        next_cursor=_next(offset, size, int(total)),
    )
