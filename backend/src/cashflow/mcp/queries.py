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
  candidates (never a guess), and nothing outside the tenant can match (RLS);
- a collection case **names what happened and what comes next** (Demo 4 finding 2, 2 Dec
  2026): `last_step` {number, name, status, sent_on}, `next_action` {kind, label, on} and,
  for an ended case, `stop_reason`. A bare "next action 2026-11-30" made an assistant claim
  "the final notice is late" when it had been sent and the next move was the call.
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

from cashflow.collections.cadence import STEP_NAMES, Cadence, Step, days_overdue, next_step
from cashflow.collections.case import DISPUTE_CLOSED, OPEN_INVOICE, load_cadence, uae_date
from cashflow.crm.holds import is_on_sales_hold
from cashflow.db.enums import (
    CollectionDraftStatus,
    CollectionOutcome,
    CollectionPause,
    CollectionStatus,
    InvoiceStatus,
)
from cashflow.db.models.access import Tenant
from cashflow.db.models.collections import CollectionCase, CollectionDraft
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.einvoice import EInvoiceSubmission
from cashflow.db.models.search import Dispute
from cashflow.einvoice.service import latest_by_invoice
from cashflow.invoices.settlement import credited_total, credits_by_invoice, settlement
from cashflow.metrics.aging import Buckets, load_aging
from cashflow.security.untrusted import data_text

NAME_CHARS = 120  # a customer's or a deal's name
TEXT_CHARS = 200  # an ASP's rejection reason
MAX_LIMIT = 50
DEFAULT_LIMIT = 20
MAX_CANDIDATES = 10
MAX_QUERY = 100
MAX_OFFSET = 10_000

# ---------------------------------------------------------------- output models


class McpAnswer(BaseModel):
    """Every tool's answer names the company it is about (P1-09, 19 Dec live run: a user with
    two companies couldn't tell which one Claude.ai had answered for). Filled by `run_tool`
    from the token's tenant, never from an argument."""

    company: str = ""


class McpMoney(BaseModel):
    amount: str  # 2 decimals, a string: never a float
    currency: str


class McpCustomerRef(BaseModel):
    code: str | None
    name: str  # customer-controlled: capped, invisible characters shown


LastStepStatus = Literal["sent", "rejected", "skipped", "blocked", "failed", "call_task_opened"]


class McpLastStep(BaseModel):
    """The last reminder step the case handled."""

    number: int  # 0 pre-due, 1 friendly, 2 firm, 3 final notice, 4 the call
    name: str  # pre_due | friendly | firm | final_notice | call
    status: LastStepStatus
    sent_on: dt.date | None  # status sent: the UAE date it went out


class McpNextAction(BaseModel):
    """What the case does next. `kind`: send_step_N (draft or send reminder N), approve_step_N
    (a draft waits for a person in the app), call_customer (reminders end: a controller task
    to call), resume (paused until the reason clears), none (the case has ended)."""

    kind: str
    label: str
    on: dt.date | None  # the UAE date it is due (None: when a person acts / the pause ends)


class McpCaseLine(BaseModel):
    status: str
    last_step: McpLastStep | None  # None: no step handled yet
    next_action: McpNextAction
    paused_reason: str | None
    stop_reason: str | None  # closed or stopped: paid, credited, cancelled, call_customer, …


class McpCreditNoteRef(BaseModel):
    number: str | None  # the ERP's credit note number (RINV/2026/00001); None until known
    amount: McpMoney
    dispute: str | None  # the dispute it resolved (D-2026-0001)


class McpInvoiceLine(BaseModel):
    number: str
    customer: McpCustomerRef
    issue_date: dt.date
    due_date: dt.date
    # Negative: days until due. None when nothing is owed (paid, credited, cancelled, or no
    # open amount: 6.6c fix, a paid invoice is never "overdue").
    days_overdue: int | None
    open: McpMoney
    total: McpMoney
    # P1-11 (22 Dec live run): a credit note is not a payment. paid = total - open - credited.
    paid: McpMoney
    credited: McpMoney  # our credit notes in the ERP (cashflow.invoices.settlement)
    credit_notes: list[McpCreditNoteRef]
    # The settlement status: open, partially_paid, paid, credited, cancelled, or with a
    # credit note partially_credited, partially_paid_and_credited, paid_and_credited.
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


class McpAging(McpAnswer):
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


class McpCustomerOverview(McpAnswer):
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


class McpInvoiceFound(McpAnswer):
    found: bool
    invoice: McpInvoiceLine | None
    einvoice_reason: str | None  # the ASP's text: capped, invisible characters shown


class McpDisputeFound(McpAnswer):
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
    last_step: McpLastStep | None
    next_action: McpNextAction
    paused_reason: str | None
    stop_reason: str | None
    last_sent_on: dt.date | None  # the last reminder sent (any step)
    open: McpMoney
    days_overdue: int | None  # None when nothing is owed (6.6c)


class McpCases(McpAnswer):
    as_of: dt.date
    status: str | None
    cases: list[McpCaseRow]
    next_cursor: str | None


# ---------------------------------------------------------------- helpers
CLOSED_INVOICE = frozenset({InvoiceStatus.PAID, InvoiceStatus.CREDITED, InvoiceStatus.CANCELLED})


def owed_days_overdue(inv: Invoice, today: dt.date) -> int | None:
    """Days past due only while money is owed: a paid, credited or cancelled invoice, or one
    with nothing open, has no "days overdue" (6.6c: the MCP tools said "41 days overdue" for
    a paid invoice)."""
    if inv.status in CLOSED_INVOICE or inv.open_amount <= 0:
        return None
    return days_overdue(inv.due_date, today)


async def company_name(s: AsyncSession) -> str:
    """The signed-in company's name (RLS: the tenants row is visible to its own tenant only)."""
    name = (await s.execute(select(Tenant.name).limit(2))).scalars().all()
    if len(name) != 1:  # pragma: no cover - RLS shows exactly the token's tenant
        raise RuntimeError("expected exactly one visible tenant")
    return data_text(name[0], NAME_CHARS) or "(no name)"


class BadArgument(ValueError):
    """An argument the assistant can fix (a tool execution error, not a protocol error)."""


def money(amount: Decimal, currency: str) -> McpMoney:
    return McpMoney(amount=f"{amount:.2f}", currency=currency)


def customer_ref(c: Customer) -> McpCustomerRef:
    return customer_ref_of(c.code, c.name)


def customer_ref_of(code: str | None, name: str | None) -> McpCustomerRef:
    return McpCustomerRef(code=data_text(code, 50), name=data_text(name, NAME_CHARS) or "(no name)")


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


# ---------------------------------------------------------------- collection cases
_DRAFT_TO_LAST: dict[CollectionDraftStatus, LastStepStatus] = {
    CollectionDraftStatus.SENT: "sent",
    CollectionDraftStatus.REJECTED: "rejected",
    CollectionDraftStatus.BLOCKED: "blocked",
    CollectionDraftStatus.FAILED: "failed",
}
_LIVE = (CollectionDraftStatus.PENDING, CollectionDraftStatus.APPROVED)
STOP_LABELS: dict[CollectionOutcome, str] = {
    CollectionOutcome.PAID: "the invoice is paid: the case is closed",
    CollectionOutcome.CREDITED: "the invoice was credited: the case is closed",
    CollectionOutcome.CANCELLED: "the invoice was cancelled: the case is closed",
    CollectionOutcome.CALL_CUSTOMER: (
        "reminders have ended (the last step): a controller task asks to call the customer"
    ),
    CollectionOutcome.STOPPED_BY_PERSON: "a person stopped this case: no more reminders",
}
PAUSE_LABELS: dict[CollectionPause, str] = {
    CollectionPause.DISPUTE: "an open dispute on the invoice",
    CollectionPause.SALES_HOLD: "a sales hold on the customer",
    CollectionPause.PROMISE_TO_PAY: "a promise to pay",
    CollectionPause.NO_CONTACT: "no allowlisted contact to write to",
    CollectionPause.EINVOICE_REJECTED: "the e-invoice was rejected",
}


def _step_name(step: int) -> str:
    return STEP_NAMES[Step(step)]


def describe_case(
    c: CollectionCase,
    drafts: dict[int, CollectionDraftStatus],
    due_date: dt.date,
    cadence: Cadence,
    today: dt.date,
) -> tuple[McpLastStep | None, McpNextAction, str | None]:
    """The case's last handled step, its next action and (ended) why it stopped: explicit, so
    nobody reads a bare date as "the reminder is late". `drafts` = the case's drafts by step
    (the newest per step; a withdrawn one doesn't count)."""
    last = None
    if c.step is not None:
        status: LastStepStatus
        if c.step == int(Step.CALL):
            status = "call_task_opened"
        else:
            handled = drafts.get(c.step)
            status = "skipped" if handled is None else _DRAFT_TO_LAST.get(handled, "skipped")
        last = McpLastStep(
            number=c.step,
            name=_step_name(c.step),
            status=status,
            sent_on=uae_date(c.last_sent_at) if status == "sent" else None,
        )
    if c.outcome is not None:  # closed or stopped
        label = f"none: {STOP_LABELS[c.outcome]}"
        return last, McpNextAction(kind="none", label=label, on=None), c.outcome.value
    if c.status is CollectionStatus.PAUSED and c.paused_reason is not None:
        why = PAUSE_LABELS[c.paused_reason]
        again = "" if c.next_action_on is None else f"; looks again on {c.next_action_on}"
        label = f"paused for {why}: reminders resume when it clears{again}"
        return last, McpNextAction(kind="resume", label=label, on=c.next_action_on), None
    live = sorted((step, st) for step, st in drafts.items() if st in _LIVE)
    if live:
        step, st = live[-1]
        name = _step_name(step)
        if st is CollectionDraftStatus.PENDING:
            label = (
                f"a person approves or rejects the {name} reminder (step {step}) in Cashflow"
                " Copilot; nothing is sent before"
            )
            return last, McpNextAction(kind=f"approve_step_{step}", label=label, on=None), None
        label = f"send the approved {name} reminder (step {step})"
        on = c.next_action_on or today
        return last, McpNextAction(kind=f"send_step_{step}", label=label, on=on), None
    when = c.next_action_on or today
    upcoming = next_step(cadence, due_date, when, c.step, uae_date(c.last_sent_at))
    if upcoming is None:
        return last, McpNextAction(kind="none", label="none: every step is handled", on=None), None
    on = c.next_action_on or upcoming.on
    if upcoming.step is Step.CALL:
        label = "reminders end: a controller task opens to call the customer (no email is sent)"
        return last, McpNextAction(kind="call_customer", label=label, on=on), None
    n = int(upcoming.step)
    label = f"draft the {_step_name(n)} reminder (step {n}); a person approves it before it is sent"
    return last, McpNextAction(kind=f"send_step_{n}", label=label, on=on), None


async def _drafts(
    s: AsyncSession, case_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[int, CollectionDraftStatus]]:
    out: dict[uuid.UUID, dict[int, CollectionDraftStatus]] = defaultdict(dict)
    if not case_ids:
        return out
    rows = await s.execute(
        select(CollectionDraft.case_id, CollectionDraft.step, CollectionDraft.status)
        .where(
            CollectionDraft.case_id.in_(case_ids),
            CollectionDraft.status != CollectionDraftStatus.WITHDRAWN,
        )
        .order_by(CollectionDraft.created_at, CollectionDraft.id)
    )
    for case_id, step, status in rows:
        out[case_id][step] = status  # the newest per step wins
    return out


async def _cases(
    s: AsyncSession, invoices: Sequence[Invoice], today: dt.date
) -> dict[uuid.UUID, McpCaseLine]:
    if not invoices:
        return {}
    due = {inv.id: inv.due_date for inv in invoices}
    rows = list(
        await s.scalars(select(CollectionCase).where(CollectionCase.invoice_id.in_(list(due))))
    )
    if not rows:
        return {}
    cadence = await load_cadence(s)
    drafts = await _drafts(s, [c.id for c in rows])
    return {
        c.invoice_id: case_line(c, drafts.get(c.id, {}), due[c.invoice_id], cadence, today)
        for c in rows
    }


def case_line(
    c: CollectionCase,
    drafts: dict[int, CollectionDraftStatus],
    due_date: dt.date,
    cadence: Cadence,
    today: dt.date,
) -> McpCaseLine:
    last, action, stop = describe_case(c, drafts, due_date, cadence, today)
    return McpCaseLine(
        status=c.status.value,
        last_step=last,
        next_action=action,
        paused_reason=None if c.paused_reason is None else c.paused_reason.value,
        stop_reason=stop,
    )


def case_summary(line: McpCaseLine | McpCaseRow) -> str:
    """One short phrase for a tool's text summary: what happened, what comes next."""
    if line.last_step is None:
        done = "no reminder step handled yet"
    else:
        ls = line.last_step
        sent = f" on {ls.sent_on}" if ls.sent_on else ""
        done = f"last step {ls.number} ({ls.name}) {ls.status}{sent}"
    a = line.next_action
    when = f" on {a.on}" if a.on else ""
    return f"case {line.status}; {done}; next action {a.kind}{when}: {a.label}"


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
    cases = await _cases(s, [inv for inv, _ in pairs], today)
    disputes = await _open_disputes(s, ids)
    credits = await credits_by_invoice(s, ids)
    out: list[McpInvoiceLine] = []
    for inv, cust in pairs:
        e = einv.get(inv.id)
        notes = credits.get(inv.id, [])
        credited = credited_total(notes)
        paid, status = settlement(inv.total_amount, inv.open_amount, credited, inv.status)
        out.append(
            McpInvoiceLine(
                number=inv.number,
                customer=customer_ref(cust),
                issue_date=inv.issue_date,
                due_date=inv.due_date,
                days_overdue=owed_days_overdue(inv, today),
                open=money(inv.open_amount, inv.currency),
                total=money(inv.total_amount, inv.currency),
                paid=money(paid, inv.currency),
                credited=money(credited, inv.currency),
                credit_notes=[
                    McpCreditNoteRef(
                        number=data_text(c.number, 50),
                        amount=money(c.amount, inv.currency),
                        dispute=data_text(c.dispute, 50),
                    )
                    for c in notes
                ],
                status=status,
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
# One implementation for this tool and the dashboard (4.6): `cashflow.metrics.aging`.


def _aging_row(customer: McpCustomerRef | None, currency: str, b: Buckets) -> McpAgingRow:
    def f(x: Decimal) -> str:
        return f"{x:.2f}"

    return McpAgingRow(
        customer=customer,
        currency=currency,
        current=f(b.amounts[0]),
        days_1_30=f(b.amounts[1]),
        days_31_60=f(b.amounts[2]),
        days_61_90=f(b.amounts[3]),
        days_over_90=f(b.amounts[4]),
        total_open=f(b.total_open),
        total_overdue=f(b.total_overdue),
    )


async def aging(
    s: AsyncSession,
    today: dt.date,
    group_by: Literal["total", "customer"],
    limit: int | None,
    cursor: str | None,
) -> McpAging:
    size, offset = clamp_limit(limit), decode_cursor(cursor)
    result = await load_aging(s, today)
    customers: list[McpAgingRow] = []
    next_cursor = None
    if group_by == "customer":
        keys = result.most_overdue()
        page = keys[offset : offset + size]
        customers = [
            _aging_row(customer_ref_of(*result.who[cid]), cur, result.customers[(cid, cur)])
            for cid, cur in page
        ]
        next_cursor = _next(offset, size, len(keys))
    return McpAging(
        as_of=today,
        group_by=group_by,
        totals=[_aging_row(None, cur, b) for cur, b in sorted(result.totals.items())],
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
    cadence = await load_cadence(s) if rows else Cadence()
    drafts = await _drafts(s, [c.id for c, _, _ in rows])
    cases: list[McpCaseRow] = []
    for c, inv, cust in rows:
        line = case_line(c, drafts.get(c.id, {}), inv.due_date, cadence, today)
        cases.append(
            McpCaseRow(
                invoice_number=inv.number,
                customer=customer_ref(cust),
                status=line.status,
                last_step=line.last_step,
                next_action=line.next_action,
                paused_reason=line.paused_reason,
                stop_reason=line.stop_reason,
                last_sent_on=uae_date(c.last_sent_at),
                open=money(inv.open_amount, inv.currency),
                days_overdue=owed_days_overdue(inv, today),
            )
        )
    return McpCases(
        as_of=today,
        status=None if status is None else status.value,
        cases=cases,
        next_cursor=_next(offset, size, int(total)),
    )
