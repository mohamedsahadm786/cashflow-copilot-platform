"""The AI step for payments the rules can't decide (BLUEPRINT 8.3; phase 2.4a, 20 Nov 2026).

    suggest(gateway, tenant_id, line, facts, …) -> Proposal | NoMatch

Two calls, because the bank reference is untrusted text (ADR-008):
1. `bank_reference` v2 (task `extract`, **quarantined**: no tools, nothing else of the tenant
   in the prompt) turns the raw reference into `BankReferenceFactsV2`. Code then keeps only
   invoice numbers of the seller's pattern and a payer name of plain characters; the
   `payment_kind` is one of six fixed words, so it can't carry an instruction either.
   A credit that is clearly **not a customer payment** (refund, bank or loan money, an
   internal transfer, other) stops here: no matcher call, the line waits for a person
   (phase 2.4d: in 2.4b every wrong answer was a refund whose amount equalled an invoice).
2. `match_ambiguous` v2 (task `reason`) sees those checked facts (incl. the kind), the
   possible payers and up to 20 candidate invoices, **never the raw text**, and answers
   `MatchVerdict`.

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
from cashflow.llm.schemas import NOT_A_CUSTOMER_PAYMENT, BankReferenceFactsV2, MatchVerdict
from cashflow.llm.types import CallContext, PromptRef
from cashflow.matching.rules import Allocation, InvoiceFacts, MatchFacts, NoMatch, Proposal

EXTRACT_PROMPT = PromptRef("bank_reference", 2)
MATCH_PROMPT = PromptRef("match_ambiguous", 2)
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


def clean_facts(raw: BankReferenceFactsV2, pattern: str) -> BankReferenceFactsV2:
    """What may leave the quarantine: invoice numbers of the seller's pattern, a payer name
    of plain characters (nothing that could carry an instruction), the two flags and the
    payment kind (a fixed word, already checked by the schema)."""
    refs = [r for r in raw.invoice_refs if re.fullmatch(pattern, r)]
    payer = raw.payer_name.strip() if raw.payer_name else None
    return BankReferenceFactsV2(
        invoice_refs=refs,
        payer_name=payer if payer and PAYER_NAME.match(payer) else None,
        mentions_bank_charges=raw.mentions_bank_charges,
        language=raw.language,
        payment_kind=raw.payment_kind,
    )


# Letters typed or scanned where a digit belongs (P2-16, the 19 Dec live run: the reference
# said `INV-2026-0O76`, a letter O, and the match reason never said so). Only inside a run of
# such characters that already holds a real digit, so the `I` of `INV` is never touched.
_LOOKALIKE_RUN = re.compile(r"[0-9OoIil|]+")
_AS_DIGIT = str.maketrans({"O": "0", "o": "0", "I": "1", "i": "1", "l": "1", "|": "1"})
_LETTER_NAMES = {"O": "letter O", "o": "letter o", "I": "letter I", "i": "letter i",
                 "l": "letter l", "|": "a bar"}  # fmt: skip


@dataclass(frozen=True, slots=True)
class ReadAs:
    """An invoice number the reference wrote with look-alike letters, read as digits."""

    written: str  # it differs from `number` only by O/o/I/i/l/|: no free text gets through
    number: str
    letters: tuple[str, ...]  # what was read as a digit, e.g. ("letter O",)


def read_typos(refs: Sequence[str], pattern: str) -> list[ReadAs]:
    """The extracted references that miss the seller's pattern only because of look-alike
    letters (O for 0, I/l for 1): each read as the number it fits. Anything else is dropped
    as before (`clean_facts`). A person still approves every suggestion."""
    out: list[ReadAs] = []
    for ref in refs:
        if len(ref) > 40 or re.fullmatch(pattern, ref):
            continue
        letters: list[str] = []

        def fix(m: re.Match[str], letters: list[str] = letters) -> str:
            run = m.group(0)
            if not any(ch.isdigit() for ch in run):
                return run
            letters.extend(_LETTER_NAMES[ch] for ch in run if ch in _LETTER_NAMES)
            return run.translate(_AS_DIGIT)

        number = _LOOKALIKE_RUN.sub(fix, ref).upper()
        if letters and re.fullmatch(pattern, number):
            out.append(ReadAs(ref, number, tuple(dict.fromkeys(letters))))
    return out


_LOOKALIKES = {"0": "0Oo", "1": "1Iil|"}


def written_with_typos(numbers: Sequence[str], reference: str) -> list[ReadAs]:
    """The checked invoice numbers that the raw reference spells only with look-alike
    letters: the quarantined extractor read `INV-2026-00l6` as `INV-2026-0016` (it often
    does, 2.4b's 40 typo lines) and the matcher never learnt there was a typo. Code finds
    the spelling in the raw text; `written` can only differ from the number by O/o/I/i/l/|
    (the pattern below allows nothing else), so no free text reaches the matcher."""
    text = re.sub(r"\s+", "", reference)
    out: list[ReadAs] = []
    for number in numbers:
        if number.upper() in text.upper():
            continue  # written as it is
        spelled = "".join(
            f"[{re.escape(_LOOKALIKES[ch])}]" if ch in _LOOKALIKES else re.escape(ch)
            for ch in number.upper()
        )
        found = re.search(spelled, text, flags=re.IGNORECASE)
        if found is None:
            continue
        written = found.group(0)
        letters = tuple(
            dict.fromkeys(
                _LETTER_NAMES[w]
                for w, n in zip(written, number.upper(), strict=True)
                if w in _LETTER_NAMES and n.isdigit()
            )
        )
        if letters:
            out.append(ReadAs(written, number, letters))
    return out


def code_only_facts(facts: MatchFacts) -> BankReferenceFactsV2:
    """The facts without the extractor: what the rules' own parser read (eval comparison,
    2.4d: does the quarantined extractor earn its call?)."""
    return BankReferenceFactsV2(
        invoice_refs=[i.number for i in facts.referenced],
        payer_name=None,
        mentions_bank_charges=False,
        language="en",
        payment_kind="unknown",
    )


def variables(
    payment: Payment,
    facts: BankReferenceFactsV2,
    cands: Sequence[InvoiceFacts],
    ctx: Context,
    typos: Sequence[ReadAs] = (),
) -> dict[str, str]:
    payers = [ctx.customer_names[c] for c in ctx.possible_payers if c in ctx.customer_names]
    how = {
        t.number: f'{t.number} (written "{t.written}" in the reference: {" and ".join(t.letters)}'
        " read as a digit)"
        for t in typos
    }
    named = [how.pop(n, n) for n in facts.invoice_refs] + list(how.values())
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
            f"- invoice numbers named: {', '.join(named) or 'none'}\n"
            f"- payer name: {facts.payer_name or 'not given'}\n"
            f"- bank charges deducted: {'yes' if facts.mentions_bank_charges else 'no'}\n"
            f"- kind of money: {facts.payment_kind.replace('_', ' ')}"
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
    *,
    use_extractor: bool = True,
) -> Proposal | NoMatch:
    """`use_extractor=False` only for the eval's comparison run; production always extracts."""
    cands = candidates(facts, ctx)
    if not cands:
        return NoMatch("AI: no open invoice could be involved", ())
    if use_extractor:
        extracted = await gateway.complete(
            task=LlmTask.EXTRACT,
            tenant_id=tenant_id,
            prompt=EXTRACT_PROMPT,
            variables={
                "pattern": ctx.invoice_pattern,
                "reference": payment.reference_text[:REFERENCE_CHARS],
            },
            schema=BankReferenceFactsV2,
            ctx=CallContext(workflow_id=workflow_id, quarantined=True),
        )
        checked = clean_facts(extracted.value, ctx.invoice_pattern)
        typos = read_typos(extracted.value.invoice_refs, ctx.invoice_pattern)
        typos += written_with_typos(checked.invoice_refs, payment.reference_text)
    else:
        checked = code_only_facts(facts)
        typos = []
    if checked.payment_kind in NOT_A_CUSTOMER_PAYMENT:
        kind = checked.payment_kind.replace("_", " ")
        return NoMatch(
            f"AI: not a customer payment ({kind}); a person decides",
            tuple(cands),
            payment_kind=checked.payment_kind,
        )
    verdict = await gateway.complete(
        task=MATCH_TASK,
        tenant_id=tenant_id,
        prompt=MATCH_PROMPT,
        variables=variables(payment, checked, cands, ctx, typos),
        schema=MatchVerdict,
        ctx=CallContext(workflow_id=workflow_id),
    )
    decision = check(verdict.value, cands, payment.amount)
    return replace(decision, model=verdict.model) if isinstance(decision, Proposal) else decision
