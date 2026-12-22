"""Cash matching against the database (docs/BLUEPRINT.md 5.4, 6, 8; BUILD_GUIDE 1.8 step 4).

    match_new_lines(sessionmaker, tenant_id)      every `new` credit line, oldest first
    match_bank_line(s, tenant_id, line_id)        one line: facts → rules → stored decision
    apply_proposal(s, tenant_id, proposal_id, …)  move the money, once

**Matching one line** (one transaction, the line locked `FOR UPDATE`):
1. Build the facts: the invoices its reference names, the payer, that payer's open invoices,
   any open invoice of exactly this amount (`rules.MatchFacts`).
2. `rules.decide()` (pure).
3. A proposal at or above the tenant's `auto_apply_threshold` (default 0.98: only R1) is
   stored and applied at once → the line is `auto_applied`. Below it → `pending_review`, the
   line is `review`, and a human approves it (`auth/approvals.py`), then `apply_proposal()`.
   No rule → the line is `unmatched` with an `unmatched_cash` task listing the candidates.
   (1.8 has no AI step yet: from 2.4 the lines with candidates go to it first, 8.3.)

A line that isn't `new` is left alone, so matching twice changes nothing.

**Applying a proposal** checks the money invariants (5.4) after locking, in a fixed order
(the proposal's rows by id → the bank line → the invoices by id), so two transactions never
wait on each other in a circle:
1. the allocations never add up to more than what is left of the payment;
2. no allocation takes an invoice's open amount below 0 (or touches a paid, credited or
   cancelled invoice: the ERP may have changed it since the proposal was made);
3. an already applied proposal is a no-op (`applied=False`), so a retry or a double click
   moves no money twice.
Then, in the same transaction: invoices `open_amount` and status, the line's
`unapplied_amount` and status, the rows `applied`, one `ar.payment.applied` per invoice
(the ERP writer registers each payment in Odoo), an audit row, and an `unmatched_cash` task
for any money left over (an overpayment).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import (
    ActorType,
    AllocationStatus,
    ArTaskKind,
    ArTaskStatus,
    BankLineStatus,
    Direction,
    InvoiceStatus,
    Role,
)
from cashflow.db.models.access import Tenant
from cashflow.db.models.cash import BankLine, BankStatement, PaymentAllocation
from cashflow.db.models.customers import ArTask, Customer, Invoice
from cashflow.events.outbox import add_event
from cashflow.invoices.numbering import tenant_shape
from cashflow.llm.gateway import LlmGateway
from cashflow.matching import ai, calibration
from cashflow.matching.clean import CustomerNames, find_invoice_refs, find_payer
from cashflow.matching.rules import (
    OPEN_STATUSES,
    InvoiceFacts,
    MatchFacts,
    NoMatch,
    Proposal,
    decide,
)
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

TENANT_CURRENCY = "AED"  # v1: every tenant books in AED (8.1)
MAX_SAME_AMOUNT = 20  # candidates "of exactly this amount" shown to a human


class ApplyError(Exception):
    """A proposal that can't be applied; nothing was changed (the caller rolls back)."""

    def __init__(self, slug: str, title: str, status: int, detail: str | None = None) -> None:
        super().__init__(title)
        self.slug, self.title, self.status, self.detail = slug, title, status, detail


@dataclass(frozen=True, slots=True)
class LineOutcome:
    bank_line_id: uuid.UUID
    status: BankLineStatus
    method: str | None = None
    confidence: Decimal | None = None
    proposal_id: uuid.UUID | None = None
    allocations: dict[str, Decimal] = field(default_factory=dict)  # invoice number → amount
    task_id: uuid.UUID | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ApplyResult:
    proposal_id: uuid.UUID
    applied: bool  # False = it was already applied: nothing changed
    total: Decimal
    unapplied_left: Decimal
    task_id: uuid.UUID | None = None


def _aed(amount: Decimal) -> str:
    return f"AED {amount:,.2f}"


# ------------------------------------------------------------------ matching


async def match_new_lines(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    statement_id: uuid.UUID | None = None,
) -> list[LineOutcome]:
    """Match every `new` credit line (only those of one statement, if given), in value-date
    order (an earlier payment changes what is open for a later one). One transaction per
    line: one bad line doesn't block the rest."""
    query = (
        select(BankLine.id)
        .join(BankStatement, BankStatement.id == BankLine.statement_id)
        .where(BankLine.status == BankLineStatus.NEW, BankLine.direction == Direction.CREDIT)
        .order_by(BankLine.value_date, BankStatement.file_name, BankLine.line_no)
    )
    if statement_id is not None:
        query = query.where(BankLine.statement_id == statement_id)
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        ids = (await s.scalars(query)).all()
    out = []
    for line_id in ids:
        try:
            async with tenant_transaction(sessionmaker, tenant_id) as s:
                out.append(await match_bank_line(s, tenant_id, line_id))
        except ApplyError as e:  # an invoice changed under us: the line stays `new`
            log.warning("bank line not matched", extra={"line": str(line_id), "why": e.slug})
    return out


async def match_bank_line(s: AsyncSession, tenant_id: uuid.UUID, line_id: uuid.UUID) -> LineOutcome:
    line = (
        await s.execute(
            select(BankLine)
            .where(BankLine.id == line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if line is None:
        raise ApplyError("not-found", "Bank line not found", 404)
    if line.status is not BankLineStatus.NEW or line.direction is not Direction.CREDIT:
        return LineOutcome(line.id, line.status)  # already decided (or a debit): no-op

    tenant = (await s.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
    facts = await _facts(s, tenant, line)
    decision = decide(facts)
    if isinstance(decision, NoMatch):
        return await _unmatched(s, tenant_id, line, decision)

    return await _store_proposal(
        s, tenant_id, line, decision, auto=decision.confidence >= tenant.auto_apply_threshold
    )


async def _store_proposal(
    s: AsyncSession, tenant_id: uuid.UUID, line: BankLine, decision: Proposal, *, auto: bool
) -> LineOutcome:
    """One proposal for a locked line: rows, audit, then applied at once (`auto`) or left for
    a person (`review`). Shared by the rules, re-matching and the AI step."""
    proposal_id = uuid.uuid4()
    for a in decision.allocations:
        s.add(
            PaymentAllocation(
                tenant_id=tenant_id,
                bank_line_id=line.id,
                invoice_id=a.invoice.id,
                proposal_id=proposal_id,
                amount=a.amount,
                confidence=decision.confidence,
                method=decision.method,
                reason=decision.reason,
                citations=[{"kind": "bank_line", "id": str(line.id), "field": "reference_text"}],
                status=AllocationStatus.PROPOSED if auto else AllocationStatus.PENDING_REVIEW,
            )
        )
    await s.flush()
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action="payment_proposal.proposed",
        subject_type="payment_proposal",
        subject_id=proposal_id,
        details=_proposal_details(line, decision, auto),
    )
    if auto:
        await apply_proposal(
            s, tenant_id, proposal_id, actor_type=ActorType.SYSTEM, actor_id=None, auto=True
        )
        status = BankLineStatus.AUTO_APPLIED
    else:
        line.status = status = BankLineStatus.REVIEW
    return LineOutcome(
        line.id,
        status,
        decision.method,
        decision.confidence,
        proposal_id,
        {a.invoice.number: a.amount for a in decision.allocations},
        reason=decision.reason,
    )


def _proposal_details(line: BankLine, p: Proposal, auto: bool) -> dict[str, Any]:
    return {
        "bank_line_id": str(line.id),
        "amount": f"{line.amount:.2f}",
        "method": p.method,
        "confidence": str(p.confidence),
        "auto_apply": auto,
        "allocations": {a.invoice.number: f"{a.amount:.2f}" for a in p.allocations},
    }


async def _unmatched(
    s: AsyncSession, tenant_id: uuid.UUID, line: BankLine, no: NoMatch
) -> LineOutcome:
    line.status = BankLineStatus.UNMATCHED
    task = ArTask(
        tenant_id=tenant_id,
        kind=ArTaskKind.UNMATCHED_CASH,
        invoice_id=None,
        title=f"Unmatched payment of {_aed(line.amount)} on {line.value_date.isoformat()}",
        details={
            "bank_line_id": str(line.id),
            "amount": f"{line.amount:.2f}",
            "reason": no.reason,
            "candidates": [
                {"invoice_id": str(i.id), "number": i.number, "open": f"{i.open_amount:.2f}"}
                for i in no.candidates
            ],
        },
        assignee_role=Role.ANALYST,
    )
    s.add(task)
    await s.flush()
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action="bank_line.unmatched",
        subject_type="bank_line",
        subject_id=line.id,
        details={"task_id": str(task.id), **task.details},
    )
    return LineOutcome(line.id, BankLineStatus.UNMATCHED, task_id=task.id, reason=no.reason)


def _invoice_facts(rows: Sequence[Invoice]) -> list[InvoiceFacts]:
    return [
        InvoiceFacts(
            id=i.id,
            number=i.number,
            customer_id=i.customer_id,
            currency=i.currency,
            issue_date=i.issue_date,
            open_amount=i.open_amount,
            status=i.status,
        )
        for i in rows
    ]


async def _invoices(s: AsyncSession, query: Select[Invoice]) -> list[InvoiceFacts]:
    return _invoice_facts((await s.scalars(query)).all())


def _open() -> Select[Invoice]:
    return select(Invoice).where(
        Invoice.status.in_(OPEN_STATUSES),
        Invoice.open_amount > 0,
        Invoice.currency == TENANT_CURRENCY,
    )


async def _facts(s: AsyncSession, tenant: Tenant, line: BankLine) -> MatchFacts:
    refs = find_invoice_refs(line.reference_text, tenant.invoice_number_pattern)
    by_number = {
        i.number: i
        for i in await _invoices(s, select(Invoice).where(Invoice.number.in_(refs.numbers)))
    }
    referenced = [by_number[n] for n in refs.numbers if n in by_number]
    unresolved = [n for n in refs.numbers if n not in by_number]
    shape = tenant_shape(tenant.invoice_number_pattern)  # short serials need one (P2-17)
    sep = shape.sep if shape is not None else "-"
    for serial in refs.short_serials:  # "INV0094": counts only if exactly one invoice fits
        hits = await _invoices(s, select(Invoice).where(Invoice.number.like(f"%{sep}{serial}")))
        if len(hits) == 1 and hits[0] not in referenced:
            referenced.append(hits[0])
        elif len(hits) != 1:
            unresolved.append(f"...{serial}")

    customers = (await s.execute(select(Customer.id, Customer.name, Customer.aliases))).all()
    payer = find_payer(
        line.reference_text,
        line.payer_name,
        [CustomerNames.of(c.id, c.name, c.aliases) for c in customers],
    )
    payer_open = (
        await _invoices(s, _open().where(Invoice.customer_id == payer.exact)) if payer.exact else []
    )
    same_amount = await _invoices(
        s,
        _open()
        .where(Invoice.open_amount == line.amount)
        .order_by(Invoice.issue_date, Invoice.number)
        .limit(MAX_SAME_AMOUNT),
    )
    return MatchFacts(
        amount=line.amount,
        currency=line.currency,
        tenant_currency=TENANT_CURRENCY,
        fee_tolerance=tenant.fee_tolerance,
        referenced=tuple(referenced),
        payer=payer.exact,
        payer_candidates=payer.candidates,
        payer_open=tuple(payer_open),
        same_amount=tuple(same_amount),
        unresolved_refs=tuple(unresolved),
    )


async def _close_unmatched_task(s: AsyncSession, line_id: uuid.UUID) -> None:
    """The line now has a proposal: its "unmatched payment" to-do is done."""
    await s.execute(
        update(ArTask)
        .where(
            ArTask.kind == ArTaskKind.UNMATCHED_CASH,
            ArTask.status == ArTaskStatus.OPEN,
            ArTask.details["bank_line_id"].astext == str(line_id),
            ArTask.details["proposal_id"].astext.is_(None),  # not an overpayment's leftover
        )
        .values(status=ArTaskStatus.DONE)
    )
    await s.flush()


async def _note_on_unmatched_task(
    s: AsyncSession, line_id: uuid.UUID, reason: str, payment_kind: str | None = None
) -> None:
    """The AI's "no" goes where the reviewer looks, not only into the audit log (found in
    the 2.8 rehearsal: a VAT refund whose amount equals an invoice still listed that invoice
    as a candidate, with nothing saying the AI had found it was a refund)."""
    await s.execute(
        update(ArTask)
        .where(
            ArTask.kind == ArTaskKind.UNMATCHED_CASH,
            ArTask.status == ArTaskStatus.OPEN,
            ArTask.details["bank_line_id"].astext == str(line_id),
        )
        .values(details=ArTask.details.op("||")(_ai_note(reason, payment_kind)))
    )


def _ai_note(reason: str, payment_kind: str | None) -> Any:
    """The keys the AI's "no" adds to the task: its sentence, and (4.6) the payment kind
    when the credit is not a customer's payment (a code from a fixed list, never free text)."""
    if payment_kind is None:
        return func.jsonb_build_object("ai_reason", reason)
    return func.jsonb_build_object("ai_reason", reason, "payment_kind", payment_kind)


async def _locked_line(s: AsyncSession, line_id: uuid.UUID) -> BankLine | None:
    return (
        await s.execute(
            select(BankLine)
            .where(BankLine.id == line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


# ------------------------------------------------------------------ re-matching (2.4a)


async def rematch_unmatched(
    sessionmaker: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> list[LineOutcome]:
    """The rules again over every `unmatched` credit line (after an ERP sync brought new or
    changed invoices: a payment can arrive before its invoice is synced). Only a line the
    rules can now decide changes; the others keep their status and their open task, so a
    sync every 15 minutes doesn't churn tasks."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        ids = (
            await s.scalars(
                select(BankLine.id)
                .where(
                    BankLine.status == BankLineStatus.UNMATCHED,
                    BankLine.direction == Direction.CREDIT,
                )
                .order_by(BankLine.value_date, BankLine.line_no)
            )
        ).all()
    out = []
    for line_id in ids:
        try:
            async with tenant_transaction(sessionmaker, tenant_id) as s:
                line = await _locked_line(s, line_id)
                if line is None or line.status is not BankLineStatus.UNMATCHED:
                    continue
                tenant = (
                    await s.execute(select(Tenant).where(Tenant.id == tenant_id))
                ).scalar_one()
                decision = decide(await _facts(s, tenant, line))
                if isinstance(decision, NoMatch):
                    continue
                await _close_unmatched_task(s, line.id)
                out.append(
                    await _store_proposal(
                        s,
                        tenant_id,
                        line,
                        decision,
                        auto=decision.confidence >= tenant.auto_apply_threshold,
                    )
                )
        except ApplyError as e:  # an invoice changed under us: try again after the next sync
            log.warning("re-match skipped", extra={"line": str(line_id), "why": e.slug})
    return out


# ------------------------------------------------------------------ the AI step (2.4a)


async def _ai_context(
    s: AsyncSession, tenant: Tenant, line: BankLine, facts: MatchFacts
) -> ai.Context:
    customers = (await s.execute(select(Customer.id, Customer.name, Customer.aliases))).all()
    payer = find_payer(
        line.reference_text,
        line.payer_name,
        [CustomerNames.of(c.id, c.name, c.aliases) for c in customers],
    )
    possible = ([payer.exact] if payer.exact else []) + [
        c for c in payer.candidates if c != payer.exact
    ]
    payer_invoices = (
        await _invoices(
            s,
            _open()
            .where(Invoice.customer_id.in_(possible))
            .order_by(Invoice.issue_date, Invoice.number)
            .limit(ai.MAX_CANDIDATES),
        )
        if possible
        else []
    )
    near = await _invoices(
        s,
        _open()
        .where(
            Invoice.open_amount.between(
                line.amount * (1 - ai.NEAR_AMOUNT), line.amount * (1 + ai.NEAR_AMOUNT)
            )
        )
        .order_by(Invoice.issue_date, Invoice.number)
        .limit(ai.MAX_CANDIDATES),
    )
    ids = {
        i.id
        for i in (*facts.referenced, *facts.payer_open, *payer_invoices, *facts.same_amount, *near)
    }
    due = {
        row.id: row.due_date
        for row in (
            await s.execute(select(Invoice.id, Invoice.due_date).where(Invoice.id.in_(ids)))
        ).all()
    }
    return ai.Context(
        invoice_pattern=tenant.invoice_number_pattern,
        customer_names={c.id: c.name for c in customers},
        possible_payers=possible,
        payer_invoices=payer_invoices,
        near_amount=near,
        due_dates=due,
    )


async def ai_match_line(
    sessionmaker: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    line_id: uuid.UUID,
    workflow_id: str | None = None,
) -> LineOutcome:
    """The AI step for one `unmatched` line (8.3). The model is called **outside** any
    database transaction (seconds, not milliseconds); the answer is then stored in a new
    one, after checking the line is still unmatched (a person may have matched it
    meanwhile). An AI proposal is auto-applied only if `calibration.auto_apply_allowed`
    says so (a calibration on real labelled lines for this prompt and model); today none
    exists, so every AI proposal goes to a person (2.4b)."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        line = await s.get(BankLine, line_id)
        if line is None:
            raise ApplyError("not-found", "Bank line not found", 404)
        if line.status is not BankLineStatus.UNMATCHED:
            return LineOutcome(line.id, line.status)
        tenant = (await s.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
        facts = await _facts(s, tenant, line)
        context = await _ai_context(s, tenant, line, facts)
        payment = ai.Payment(line.amount, line.currency, line.value_date, line.reference_text or "")
    decision = await ai.suggest(gateway, tenant_id, payment, facts, context, workflow_id)
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        locked = await _locked_line(s, line_id)
        if locked is None or locked.status is not BankLineStatus.UNMATCHED:
            return LineOutcome(
                line_id, BankLineStatus.UNMATCHED if locked is None else locked.status
            )
        if isinstance(decision, NoMatch):
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="bank_line.ai_no_match",
                subject_type="bank_line",
                subject_id=locked.id,
                details={
                    "reason": decision.reason[:400],
                    "prompt": str(ai.MATCH_PROMPT),
                    **(
                        {}
                        if decision.payment_kind is None
                        else {"payment_kind": decision.payment_kind}
                    ),
                },
            )
            await _note_on_unmatched_task(
                s, locked.id, decision.reason[:400], decision.payment_kind
            )
            return LineOutcome(locked.id, locked.status, reason=decision.reason)
        await _close_unmatched_task(s, locked.id)
        auto = calibration.auto_apply_allowed(decision, tenant.auto_apply_threshold)
        return await _store_proposal(s, tenant_id, locked, decision, auto=auto)


# ------------------------------------------------------------------ applying


async def apply_proposal(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    proposal_id: uuid.UUID,
    *,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    auto: bool = False,
) -> ApplyResult:
    """Apply an approved proposal (or, with `auto`, a fresh one at or above the threshold)."""
    rows = (
        await s.scalars(
            select(PaymentAllocation)
            .where(PaymentAllocation.proposal_id == proposal_id)
            .order_by(PaymentAllocation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    if not rows:
        raise ApplyError("not-found", "Proposal not found", 404)
    total = sum((r.amount for r in rows), Decimal(0))
    statuses = {r.status for r in rows}
    line_ids = {r.bank_line_id for r in rows}
    if len(line_ids) != 1:
        raise ApplyError("inconsistent-subject", "The proposal spans several bank lines", 409)

    line = (
        await s.execute(
            select(BankLine)
            .where(BankLine.id == rows[0].bank_line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    if statuses == {AllocationStatus.APPLIED}:  # 3. idempotent
        return ApplyResult(proposal_id, False, total, line.unapplied_amount)
    wanted = AllocationStatus.PROPOSED if auto else AllocationStatus.APPROVED
    if statuses != {wanted}:
        raise ApplyError(
            "not-approved",
            "Only an approved proposal can be applied",
            409,
            detail=", ".join(sorted(st.value for st in statuses)),
        )

    invoices = {
        i.id: i
        for i in (
            await s.scalars(
                select(Invoice)
                .where(Invoice.id.in_([r.invoice_id for r in rows]))
                .order_by(Invoice.id)
                .with_for_update()
                # Re-read: the session may hold these invoices from building the facts, and
                # the invariants must be checked on the locked, current values.
                .execution_options(populate_existing=True)
            )
        ).all()
    }
    if total > line.unapplied_amount:  # 1.
        raise ApplyError(
            "over-allocated",
            "The allocations exceed what is left of the payment",
            409,
            detail=f"{_aed(total)} > {_aed(line.unapplied_amount)} left",
        )
    for r in rows:  # 2.
        inv = invoices[r.invoice_id]
        bad = inv.status not in OPEN_STATUSES or inv.currency != line.currency
        if bad or r.amount > inv.open_amount:
            raise ApplyError(
                "invoice-changed",
                "An invoice changed since the proposal was made",
                409,
                detail=f"{inv.number}: {inv.status.value}, {_aed(inv.open_amount)} open",
            )

    for r in rows:
        inv = invoices[r.invoice_id]
        inv.open_amount -= r.amount
        inv.status = InvoiceStatus.PAID if inv.open_amount == 0 else InvoiceStatus.PARTIALLY_PAID
    line.unapplied_amount -= total
    line.status = BankLineStatus.AUTO_APPLIED if auto else BankLineStatus.APPLIED
    await s.execute(
        update(PaymentAllocation)
        .where(PaymentAllocation.proposal_id == proposal_id)
        .values(status=AllocationStatus.APPLIED, applied_at=func.now())
    )
    approved_by = rows[0].approved_by
    for r in rows:
        inv = invoices[r.invoice_id]
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.payment.applied",
            aggregate_type="invoice",
            aggregate_id=inv.id,
            payload={
                "proposal_id": str(proposal_id),
                "bank_line_id": str(line.id),
                "invoice_id": str(inv.id),
                "invoice_number": inv.number,
                "amount": f"{r.amount:.2f}",
                "currency": line.currency,
                "value_date": line.value_date.isoformat(),
                "method": r.method,
                "approved_by": None if approved_by is None else str(approved_by),
            },
        )
    task_id = None
    if line.unapplied_amount:  # an overpayment: the rest is a task for a human
        task_id = await _leftover_task(s, tenant_id, line, proposal_id)
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action="payment_proposal.applied",
        subject_type="payment_proposal",
        subject_id=proposal_id,
        details={
            "bank_line_id": str(line.id),
            "total": f"{total:.2f}",
            "auto_apply": auto,
            "allocations": {invoices[r.invoice_id].number: f"{r.amount:.2f}" for r in rows},
            "unapplied_left": f"{line.unapplied_amount:.2f}",
        },
    )
    await s.flush()
    return ApplyResult(proposal_id, True, total, line.unapplied_amount, task_id)


async def _leftover_task(
    s: AsyncSession, tenant_id: uuid.UUID, line: BankLine, proposal_id: uuid.UUID
) -> uuid.UUID:
    task = ArTask(
        tenant_id=tenant_id,
        kind=ArTaskKind.UNMATCHED_CASH,
        invoice_id=None,
        title=f"{_aed(line.unapplied_amount)} left over from a payment of {_aed(line.amount)}",
        details={
            "bank_line_id": str(line.id),
            "proposal_id": str(proposal_id),
            "unapplied": f"{line.unapplied_amount:.2f}",
        },
        assignee_role=Role.ANALYST,
    )
    s.add(task)
    await s.flush()
    return task.id


# ------------------------------------------------------------------ a human's own match

MANUAL_CONFIDENCE = Decimal("1.000")  # a person chose it; the approval rules still apply


async def manual_match(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    line_id: uuid.UUID,
    allocations: Sequence[tuple[uuid.UUID, Decimal]],
    *,
    user_id: uuid.UUID,
    comment: str | None = None,
) -> uuid.UUID:
    """A person picks the invoices for a line (`POST /bank-lines/{id}/match`): a new proposal
    in `pending_review`. Any suggestion still waiting for a decision is `superseded`. The
    person who made it can't approve it (maker-checker, `auth/approvals.py`); it goes through
    the same limits as any other proposal and moves no money until then."""
    line = (
        await s.execute(
            select(BankLine)
            .where(BankLine.id == line_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if line is None:
        raise ApplyError("not-found", "Bank line not found", 404)
    if line.direction is not Direction.CREDIT or line.status not in {
        BankLineStatus.REVIEW,
        BankLineStatus.UNMATCHED,
    }:
        raise ApplyError(
            "not-matchable",
            "Only a payment waiting for review or unmatched can be matched by hand",
            409,
            detail=f"Its status is {line.status.value}.",
        )
    ids = [i for i, _ in allocations]
    if not ids or len(set(ids)) != len(ids):
        raise ApplyError("bad-allocations", "Name each invoice once", 422)
    total = sum((a for _, a in allocations), Decimal(0))
    if total > line.unapplied_amount:
        raise ApplyError(
            "over-allocated",
            "The allocations exceed what is left of the payment",
            422,
            detail=f"{_aed(total)} > {_aed(line.unapplied_amount)} left",
        )
    invoices = {
        i.id: i for i in (await s.scalars(select(Invoice).where(Invoice.id.in_(ids)))).all()
    }
    for invoice_id, amount in allocations:
        inv = invoices.get(invoice_id)
        if inv is None:
            raise ApplyError("not-found", "Invoice not found", 404)
        if inv.status not in OPEN_STATUSES or amount > inv.open_amount:
            raise ApplyError(
                "invoice-not-open",
                "An allocation is more than the invoice's open amount",
                422,
                detail=f"{inv.number}: {inv.status.value}, {_aed(inv.open_amount)} open",
            )

    await s.execute(
        update(PaymentAllocation)
        .where(
            PaymentAllocation.bank_line_id == line.id,
            PaymentAllocation.status.in_(
                [AllocationStatus.PENDING_REVIEW, AllocationStatus.AWAITING_CONTROLLER]
            ),
        )
        .values(status=AllocationStatus.SUPERSEDED)
    )
    proposal_id = uuid.uuid4()
    reason = "Matched by hand" + (f": {comment}" if comment else "")
    for invoice_id, amount in allocations:
        s.add(
            PaymentAllocation(
                tenant_id=tenant_id,
                bank_line_id=line.id,
                invoice_id=invoice_id,
                proposal_id=proposal_id,
                amount=amount,
                confidence=MANUAL_CONFIDENCE,
                method="manual",
                reason=reason,
                citations=[{"kind": "manual", "by": str(user_id)}],
                status=AllocationStatus.PENDING_REVIEW,
            )
        )
    line.status = BankLineStatus.REVIEW
    await _close_unmatched_task(s, line.id)
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.USER,
        actor_id=user_id,
        action="payment_proposal.proposed",
        subject_type="payment_proposal",
        subject_id=proposal_id,
        details={
            "bank_line_id": str(line.id),
            "amount": f"{line.amount:.2f}",
            "method": "manual",
            "allocations": {invoices[i].number: f"{a:.2f}" for i, a in allocations},
        },
    )
    return proposal_id
