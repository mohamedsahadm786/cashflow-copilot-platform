"""The matching rules R1-R6 (docs/BLUEPRINT.md 8.2). Pure functions: facts in, decision out.

    decide(facts) -> Proposal | NoMatch

Each rule looks at one `MatchFacts` (the payment, the invoices its reference names, the
payer, that payer's open invoices) and returns a `Proposal` (confidence, method, allocations)
or `None`. **The first rule that fires wins**, in this order:

| Rule | When | Confidence |
|---|---|---|
| R1 | one invoice named, amount = its open amount, payer = its customer | 0.99 |
| R2 | one invoice named, amount = its open amount, payer unknown | 0.95 |
| R3 | several invoices named, their open amounts sum to the payment | 0.97 |
| R4 | one invoice named, the payment is less (a partial payment) | 0.85 |
| R5 | nothing named; the payer has exactly one open invoice of that amount | 0.93 |
| R6 | nothing named; exactly one group of 2-5 of the payer's open invoices sums to it | 0.90 |
| over | invoices named, the payment is **more**: their open amounts, the rest unapplied | 0.85 |

Only R1 reaches the default auto-apply threshold (0.98); everything else is a proposal a
human approves. Nothing fired → `NoMatch` with the candidates a human (or, from 2.4, the AI
step) should look at.

Safety rules that hold for every rule:
- an allocation is never more than the invoice's open amount, and the allocations never add
  up to more than the payment (the money invariants, 5.4; `apply_proposal` checks again);
- a payer who is **known and different** from the named invoice's customer stops R1-R4 and
  "over": the reference and the payer disagree, so a human decides;
- an invoice that is already paid is never allocated; naming one is called out in `reason`
  (it is often a double payment).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from cashflow.db.enums import InvoiceStatus
from cashflow.matching.subset_sum import MAX_INVOICES, exact_combinations

CENT = Decimal("0.01")
OPEN_STATUSES = frozenset({InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID})


@dataclass(frozen=True, slots=True)
class InvoiceFacts:
    id: uuid.UUID
    number: str
    customer_id: uuid.UUID
    currency: str
    issue_date: dt.date
    open_amount: Decimal
    status: InvoiceStatus

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES and self.open_amount > 0


@dataclass(frozen=True, slots=True)
class MatchFacts:
    """Everything the rules may look at for one credit line. Built by the caller (the
    database in `service.py`, the corpus in `evals/cash/run.py`), so the rules stay pure."""

    amount: Decimal
    currency: str
    tenant_currency: str
    fee_tolerance: Decimal
    referenced: tuple[InvoiceFacts, ...]  # invoices the reference names, in its order
    payer: uuid.UUID | None  # the exact payer (clean.find_payer), if any
    payer_candidates: tuple[uuid.UUID, ...] = ()
    payer_open: tuple[InvoiceFacts, ...] = ()  # the exact payer's open invoices
    same_amount: tuple[InvoiceFacts, ...] = ()  # any open invoice of exactly this amount
    unresolved_refs: tuple[str, ...] = field(default=())  # named but not found


@dataclass(frozen=True, slots=True)
class Allocation:
    invoice: InvoiceFacts
    amount: Decimal


@dataclass(frozen=True, slots=True)
class Proposal:
    confidence: Decimal
    method: str
    allocations: tuple[Allocation, ...]
    reason: str
    model: str | None = None  # the AI model that answered (2.4b's gate needs it); rules: None

    @property
    def total(self) -> Decimal:
        return sum((a.amount for a in self.allocations), Decimal(0))


@dataclass(frozen=True, slots=True)
class NoMatch:
    reason: str
    candidates: tuple[InvoiceFacts, ...]
    # 4.6: the AI step found the credit is not a customer's payment (`refund`, `bank_or_loan`,
    # `internal_transfer`, `other_non_customer`): kept on the line's task as a code, so the
    # dashboard leaves it out of the auto-apply rate's denominator. Rules: always None.
    payment_kind: str | None = None


def _aed(amount: Decimal) -> str:
    return f"{amount:,.2f}"


def _named_open(f: MatchFacts) -> list[InvoiceFacts]:
    return [i for i in f.referenced if i.is_open and i.currency == f.tenant_currency]


def _payer_disagrees(f: MatchFacts, invoices: Sequence[InvoiceFacts]) -> bool:
    return f.payer is not None and any(i.customer_id != f.payer for i in invoices)


def _fee_note(gap: Decimal) -> str:
    return f"; AED {_aed(gap)} short, within the bank-fee tolerance" if gap else ""


def _closed_note(f: MatchFacts) -> str:
    closed = [i.number for i in f.referenced if not i.is_open]
    if not closed:
        return ""
    return f"; {', '.join(closed)} already paid (a double payment?)"


# ------------------------------------------------------------------ the rules


def r1_reference_amount_payer(f: MatchFacts) -> Proposal | None:
    named = _named_open(f)
    if len(named) != 1 or f.payer is None or _payer_disagrees(f, named):
        return None
    inv = named[0]
    gap = inv.open_amount - f.amount
    if not 0 <= gap <= f.fee_tolerance:
        return None
    return Proposal(
        Decimal("0.99"),
        "rule:reference+amount+payer",
        (Allocation(inv, f.amount),),
        f"{inv.number} named, amount = its open amount, payer = its customer"
        f"{_fee_note(gap)}{_closed_note(f)}",
    )


def r2_reference_amount(f: MatchFacts) -> Proposal | None:
    named = _named_open(f)
    if len(named) != 1 or f.payer is not None:
        return None
    inv = named[0]
    gap = inv.open_amount - f.amount
    if not 0 <= gap <= f.fee_tolerance:
        return None
    return Proposal(
        Decimal("0.95"),
        "rule:reference+amount",
        (Allocation(inv, f.amount),),
        f"{inv.number} named, amount = its open amount; payer not recognised"
        f"{_fee_note(gap)}{_closed_note(f)}",
    )


def r3_multi_reference(f: MatchFacts) -> Proposal | None:
    named = _named_open(f)
    if len(named) < 2 or _payer_disagrees(f, named):
        return None
    total = sum((i.open_amount for i in named), Decimal(0))
    gap = total - f.amount
    if not 0 <= gap <= f.fee_tolerance:
        return None
    # A fee shortfall comes off the last invoice; every other one is paid in full.
    allocations = [Allocation(i, i.open_amount) for i in named[:-1]]
    allocations.append(Allocation(named[-1], named[-1].open_amount - gap))
    return Proposal(
        Decimal("0.97"),
        "rule:multi_reference",
        tuple(allocations),
        f"{', '.join(i.number for i in named)} named, their open amounts sum to the payment"
        f"{_fee_note(gap)}{_closed_note(f)}",
    )


def r4_reference_partial(f: MatchFacts) -> Proposal | None:
    named = _named_open(f)
    if len(named) != 1 or _payer_disagrees(f, named):
        return None
    inv = named[0]
    if f.amount >= inv.open_amount - f.fee_tolerance:
        return None
    return Proposal(
        Decimal("0.85"),
        "rule:reference_partial",
        (Allocation(inv, f.amount),),
        f"{inv.number} named; a partial payment of AED {_aed(f.amount)}"
        f" of AED {_aed(inv.open_amount)} open{_closed_note(f)}",
    )


def r5_payer_amount(f: MatchFacts) -> Proposal | None:
    if f.referenced or f.unresolved_refs or f.payer is None:
        return None
    same = [i for i in f.payer_open if i.open_amount == f.amount]
    if len(same) != 1:
        return None
    inv = same[0]
    return Proposal(
        Decimal("0.93"),
        "rule:payer+amount",
        (Allocation(inv, f.amount),),
        f"No invoice named; {inv.number} is the payer's only open invoice of this amount",
    )


def r6_payer_subset_sum(f: MatchFacts) -> Proposal | None:
    if f.referenced or f.unresolved_refs or f.payer is None:
        return None
    groups = _groups(f)
    if len(groups) != 1:
        return None
    group = groups[0]
    return Proposal(
        Decimal("0.90"),
        "rule:payer+subset_sum",
        tuple(Allocation(i, i.open_amount) for i in group),
        f"No invoice named; {', '.join(i.number for i in group)} is the only group of the"
        f" payer's open invoices that sums to the payment",
    )


def overpayment(f: MatchFacts) -> Proposal | None:
    """Not one of R1-R6 in 8.2's table but its "Overpayment" note: allocate the named
    invoices' open amounts, the rest stays unapplied (an `unmatched_cash` task on apply)."""
    named = _named_open(f)
    if not named or _payer_disagrees(f, named):
        return None
    total = sum((i.open_amount for i in named), Decimal(0))
    if f.amount <= total:
        return None
    return Proposal(
        Decimal("0.85"),
        "rule:reference_overpayment",
        tuple(Allocation(i, i.open_amount) for i in named),
        f"{', '.join(i.number for i in named)} named; the payment is AED"
        f" {_aed(f.amount - total)} more than their open amounts{_closed_note(f)}",
    )


RULES: tuple[Callable[[MatchFacts], Proposal | None], ...] = (
    r1_reference_amount_payer,
    r2_reference_amount,
    r3_multi_reference,
    r4_reference_partial,
    r5_payer_amount,
    r6_payer_subset_sum,
    overpayment,
)


# ------------------------------------------------------------------ deciding


def _oldest(invoices: Sequence[InvoiceFacts]) -> list[InvoiceFacts]:
    return sorted(invoices, key=lambda i: (i.issue_date, i.number))[:MAX_INVOICES]


def _groups(f: MatchFacts) -> list[tuple[InvoiceFacts, ...]]:
    pool = {i.id: i for i in _oldest(f.payer_open)}
    found = exact_combinations(
        [(i.id, int(i.open_amount / CENT)) for i in pool.values()], int(f.amount / CENT)
    )
    return [tuple(pool[k] for k in group) for group in found]


def _unique(invoices: Sequence[InvoiceFacts]) -> tuple[InvoiceFacts, ...]:
    return tuple({i.id: i for i in invoices}.values())


def decide(f: MatchFacts) -> Proposal | NoMatch:
    if f.currency != f.tenant_currency:
        return NoMatch(f"Paid in {f.currency}, not {f.tenant_currency}: a human decides", ())
    for rule in RULES:
        proposal = rule(f)
        if proposal is not None:
            return proposal

    named = _named_open(f)
    if f.referenced and not named:
        return NoMatch(
            f"Names {', '.join(i.number for i in f.referenced)}, already paid (a double payment?)",
            _unique(f.same_amount),
        )
    if named and _payer_disagrees(f, named):
        return NoMatch(
            "The reference and the payer point to different customers",
            _unique([*named, *f.same_amount]),
        )
    if not f.referenced and f.payer is not None:
        same = [i for i in f.payer_open if i.open_amount == f.amount]
        if len(same) > 1:
            return NoMatch("Several of the payer's open invoices have this amount", _unique(same))
        groups = _groups(f)
        if len(groups) > 1:
            return NoMatch(
                "Several groups of the payer's open invoices sum to the payment",
                _unique([i for g in groups for i in g]),
            )
    unknown = f"; names {', '.join(f.unresolved_refs)}, not found" if f.unresolved_refs else ""
    candidates = _unique([*named, *f.same_amount])
    if candidates:
        return NoMatch(f"No rule fired; candidates for a human{unknown}", candidates)
    return NoMatch(
        f"No candidates: nothing names an open invoice or matches the amount{unknown}", ()
    )
