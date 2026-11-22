"""The AI step for payments the rules can't decide (BLUEPRINT 8.3; phase 2.4a, 20 Nov 2026).

    suggest(gateway, tenant_id, line, facts, …) -> Proposal | NoMatch

Two calls, because the bank reference is untrusted text (ADR-008):
1. `bank_reference` v1 (task `extract`, **quarantined**: no tools, nothing else of the tenant
   in the prompt) turns the raw reference into `BankReferenceFacts`. Code then keeps only
   invoice numbers of the seller's pattern and a payer name of plain characters.
2. `match_ambiguous` v1 (task `reason`) sees those checked facts, the possible payers and
   up to 20 candidate invoices, **never the raw text**, and answers `MatchVerdict`.

Then code checks the verdict (`check`): every invoice a candidate, each amount > 0 and at
most that invoice's open amount, the total at most the payment. Anything else is rejected
("AI answer rejected", 8.3). The proposal carries the model that answered, because
calibration is per prompt version **and** model: `calibration.auto_apply_allowed` decides
whether it may skip the person (2.4b: on today's evidence it never does).
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

from cashflow.db.enums import LlmTask
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import BankReferenceFacts, MatchVerdict
from cashflow.llm.types import CallContext, PromptRef
from cashflow.matching.rules import Allocation, InvoiceFacts, MatchFacts, NoMatch, Proposal

EXTRACT_PROMPT = PromptRef("bank_reference", 1)
MATCH_PROMPT = PromptRef("match_ambiguous", 1)
MATCH_TASK = LlmTask.REASON  # Sonnet, medium effort; 2.4b measured Haiku against it
METHOD = f"ai:{MATCH_PROMPT}"
MAX_CANDIDATES = 20
NEAR_AMOUNT = Decimal("0.01")  # "about the same amount": within 1%
PAYER_NAME = re.compile(r"^[\w .,&'()/-]{1,80}$")  # letters (any script), digits, punctuation
REFERENCE_CHARS = 1000  # the rules cut the text here too


@dataclass(frozen=True, slots=True)
class Payment:
    amount: Decimal
    currency: str
    value_date: dt.date
    reference_text: str


@dataclass(frozen=True, slots=True)
class Context:
    """What the database (or the eval) knows besides the rules' facts."""

    invoice_pattern: str
    customer_names: Mapping[uuid.UUID, str]
    possible_payers: Sequence[uuid.UUID]  # exact payer and fuzzy look-alikes
    payer_invoices: Sequence[InvoiceFacts]  # open invoices of every possible payer
    near_amount: Sequence[InvoiceFacts]  # open invoices within 1% of the payment
    due_dates: Mapping[uuid.UUID, dt.date]


def candidates(facts: MatchFacts, ctx: Context) -> list[InvoiceFacts]:
    """At most 20 open invoices, most telling first: named, the payer's, same amount, near
    amount. Each once."""
    seen: set[uuid.UUID] = set()
    out: list[InvoiceFacts] = []
    for group in (
        facts.referenced,
        facts.payer_open,
        ctx.payer_invoices,
        facts.same_amount,
        ctx.near_amount,
    ):
        for inv in group:
            if inv.is_open and inv.currency == facts.tenant_currency and inv.id not in seen:
                seen.add(inv.id)
                out.append(inv)
    return out[:MAX_CANDIDATES]


def clean_facts(raw: BankReferenceFacts, pattern: str) -> BankReferenceFacts:
    """What may leave the quarantine: invoice numbers of the seller's pattern, a payer name
    of plain characters (nothing that could carry an instruction), the two flags."""
    refs = [r for r in raw.invoice_refs if re.fullmatch(pattern, r)]
    payer = raw.payer_name.strip() if raw.payer_name else None
    return BankReferenceFacts(
        invoice_refs=refs,
        payer_name=payer if payer and PAYER_NAME.match(payer) else None,
        mentions_bank_charges=raw.mentions_bank_charges,
        language=raw.language,
    )


def variables(
    payment: Payment, facts: BankReferenceFacts, cands: Sequence[InvoiceFacts], ctx: Context
) -> dict[str, str]:
    payers = [ctx.customer_names[c] for c in ctx.possible_payers if c in ctx.customer_names]
    rows = [
        f"- {i.number} | {ctx.customer_names.get(i.customer_id, '?')} | issued {i.issue_date}"
        f" | due {ctx.due_dates.get(i.id, '?')} | open {i.open_amount:.2f} {i.currency}"
        for i in cands
    ]
    return {
        "amount": f"{payment.amount:.2f}",
        "currency": payment.currency,
        "value_date": payment.value_date.isoformat(),
        "facts": (
            f"- invoice numbers named: {', '.join(facts.invoice_refs) or 'none'}\n"
            f"- payer name: {facts.payer_name or 'not given'}\n"
            f"- bank charges deducted: {'yes' if facts.mentions_bank_charges else 'no'}"
        ),
        "payers": "\n".join(f"- {n}" for n in payers) or "- none recognised",
        "candidates": "\n".join(rows) or "- none",
    }


def check(
    verdict: MatchVerdict, cands: Sequence[InvoiceFacts], amount: Decimal
) -> Proposal | NoMatch:
    """Code, not the model, decides whether the answer may become a proposal."""
    if not verdict.allocations:
        return NoMatch(f"AI: no confident match. {verdict.reason}", tuple(cands))
    by_number = {i.number: i for i in cands}
    allocations: list[Allocation] = []
    for a in verdict.allocations:
        inv = by_number.get(a.invoice_number)
        try:
            money = Decimal(a.amount)
        except InvalidOperation:  # pragma: no cover - the schema's pattern prevents it
            money = Decimal(-1)
        if inv is None or money <= 0 or money > inv.open_amount:
            return NoMatch(f"AI answer rejected: {a.invoice_number} {a.amount}", tuple(cands))
        if any(x.invoice.id == inv.id for x in allocations):
            return NoMatch(f"AI answer rejected: {a.invoice_number} twice", tuple(cands))
        allocations.append(Allocation(inv, money))
    if sum((x.amount for x in allocations), Decimal(0)) > amount:
        return NoMatch("AI answer rejected: more than the payment", tuple(cands))
    return Proposal(
        confidence=Decimal(str(round(verdict.confidence, 3))),
        method=METHOD,
        allocations=tuple(allocations),
        reason=verdict.reason,
    )


async def suggest(
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    payment: Payment,
    facts: MatchFacts,
    ctx: Context,
    workflow_id: str | None = None,
) -> Proposal | NoMatch:
    cands = candidates(facts, ctx)
    if not cands:
        return NoMatch("AI: no open invoice could be involved", ())
    extracted = await gateway.complete(
        task=LlmTask.EXTRACT,
        tenant_id=tenant_id,
        prompt=EXTRACT_PROMPT,
        variables={
            "pattern": ctx.invoice_pattern,
            "reference": payment.reference_text[:REFERENCE_CHARS],
        },
        schema=BankReferenceFacts,
        ctx=CallContext(workflow_id=workflow_id, quarantined=True),
    )
    checked = clean_facts(extracted.value, ctx.invoice_pattern)
    verdict = await gateway.complete(
        task=MATCH_TASK,
        tenant_id=tenant_id,
        prompt=MATCH_PROMPT,
        variables=variables(payment, checked, cands, ctx),
        schema=MatchVerdict,
        ctx=CallContext(workflow_id=workflow_id),
    )
    decision = check(verdict.value, cands, payment.amount)
    return replace(decision, model=verdict.model) if isinstance(decision, Proposal) else decision
