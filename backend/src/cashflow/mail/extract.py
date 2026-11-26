"""The quarantined email extractor and its grounding check (BLUEPRINT 9.4 `EmailIngest`
step 3; phase 3.3, approved 26 Nov 2026).

    extract(gateway, tenant_id, subject, body_text) -> GatewayResult[EmailFacts]
    check(facts, subject, body_text, known_refs)    -> Checked (is_valid, validation_errors)
    agent_view(facts_json, is_valid)                -> EmailFactsForAgents | None

**Who gets extracted:** only an email the classifier put in one of the four classes that
lead to work (`EXTRACT_CLASSES`). Spam and other stop after the classifier: they stay
visible to a person, nothing is deleted.

**The call** mirrors the classifier (ADR-008 layer 1): prompt `extract_email_facts`, task
`extract` (Haiku), quarantined, no tools, nothing of the tenant in the prompt. The input is
the same as the classifier's (`classify.variables`: the subject and the first 8,000
characters of the body, delimiter tags defused). An answer that doesn't fit `EmailFacts`
after the gateway's one repair is a `SchemaError`: the email goes to a person.

**The grounding check (layer 2b, code after the model):** a schema proves the *shape* of an
answer, not that it is true. A model can invent an invoice number of the right shape, add
two amounts up, or copy what an injection tells it to say. So every invoice number and
every amount must be **written in the text the model was shown**:
- invoice numbers: case-insensitive, Arabic-Indic digits read as ASCII;
- amounts: as a number, whatever the written form: `24085`, `24,085`, `24,085.00`,
  `AED 24,085` and the same in Arabic-Indic digits all ground 24085.00 (the digits inside
  an invoice number don't count as an amount).
One value that isn't there makes the facts **invalid**: they are stored with the reason
(`not_in_email` naming the field and the values) and the email goes to `needs_review`.
Nothing is silently dropped: a person sees what the model said and why it was refused.

**An unknown invoice** (written in the email, but not one of the tenant's invoices) is kept
and flagged (`unknown_invoice`, not blocking): a customer's typo is evidence for a person,
not a reason to throw the facts away.

**The agent view** (`agent_view`): only valid facts, and never `quoted_text` (the email's
own words, for a person only). The dispute agent (3.6) reads this and nothing else.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from cashflow.db.enums import EmailClassification, LlmTask
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import ARABIC_DIGITS, EmailFacts, EmailFactsForAgents
from cashflow.llm.types import CallContext, GatewayResult, PromptRef
from cashflow.mail import classify

PROMPT = PromptRef("extract_email_facts", 1)
TASK = LlmTask.EXTRACT
MAX_BODY_CHARS = classify.MAX_BODY_CHARS  # the same text, the same cost cap

# The classes whose emails are read for facts (approved 26 Nov 2026).
EXTRACT_CLASSES: frozenset[str] = frozenset(
    {
        EmailClassification.DISPUTE.value,
        EmailClassification.REMITTANCE.value,
        EmailClassification.PROMISE_TO_PAY.value,
        EmailClassification.QUERY.value,
    }
)

# validation_errors codes. A blocking one makes the facts invalid (→ needs_review).
NOT_IN_EMAIL = "not_in_email"
UNKNOWN_INVOICE = "unknown_invoice"
BLOCKING_CODES: frozenset[str] = frozenset({NOT_IN_EMAIL})

# Arabic thousands (U+066C) and decimal (U+066B) separators, read as `,` and `.`.
_ARABIC_SEPARATORS = str.maketrans({"\u066c": ",", "\u066b": "."})
_REF_IN_TEXT = re.compile(r"(?<![A-Z0-9])INV-\d{4}-\d{4}(?!\d)", re.IGNORECASE)
# A number as people write money: grouped by commas in threes (24,085) or not (24085), with
# an optional decimal part. Not a piece of a longer number (the look-behinds).
_NUMBER_IN_TEXT = re.compile(r"(?<!\d)(?<!\d[.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?!\d)")


def variables(subject: str, body_text: str | None) -> dict[str, str]:
    """Exactly the classifier's variables (same cap, same tag defusing)."""
    return classify.variables(subject, body_text)


def seen_text(subject: str, body_text: str | None) -> str:
    """The text the model was shown (before defusing, which touches only `<` of our tags):
    a value can only be grounded in what the model could read."""
    return f"{subject.strip()}\n{(body_text or '')[:MAX_BODY_CHARS].strip()}"


def _normal(text: str) -> str:
    return text.translate(ARABIC_DIGITS).translate(_ARABIC_SEPARATORS)


def refs_in(text: str) -> set[str]:
    """Every invoice number written in `text`, upper case."""
    return {m.upper() for m in _REF_IN_TEXT.findall(_normal(text))}


def amounts_in(text: str) -> set[Decimal]:
    """Every number written in `text` (invoice numbers taken out first), as a Decimal: the
    set compares by value, so 24085 and 24085.00 are the same member."""
    plain = _REF_IN_TEXT.sub(" ", _normal(text))
    found: set[Decimal] = set()
    for whole, fraction in _NUMBER_IN_TEXT.findall(plain):
        try:
            found.add(Decimal(whole.replace(",", "") + fraction))
        except InvalidOperation:  # pragma: no cover - the pattern only matches digits
            continue
    return found


@dataclass(frozen=True, slots=True)
class Checked:
    is_valid: bool
    validation_errors: list[dict[str, Any]]


def _issue(field: str, code: str, values: list[str]) -> dict[str, Any]:
    return {"field": field, "code": code, "values": values, "blocking": code in BLOCKING_CODES}


def check(
    facts: EmailFacts, subject: str, body_text: str | None, known_refs: Collection[str]
) -> Checked:
    """The grounding check. `known_refs` = the tenant's invoice numbers among the extracted
    ones (upper case). Invalid when any invoice number or amount is not in the email."""
    text = seen_text(subject, body_text)
    issues = []
    in_text = refs_in(text)
    ungrounded_refs = [r for r in facts.invoice_refs if r not in in_text]
    if ungrounded_refs:
        issues.append(_issue("invoice_refs", NOT_IN_EMAIL, ungrounded_refs))
    numbers = amounts_in(text)
    ungrounded_amounts = [str(a) for a in facts.amounts if a not in numbers]
    if ungrounded_amounts:
        issues.append(_issue("amounts", NOT_IN_EMAIL, ungrounded_amounts))
    unknown = [r for r in facts.invoice_refs if r in in_text and r not in known_refs]
    if unknown:
        issues.append(_issue("invoice_refs", UNKNOWN_INVOICE, unknown))
    return Checked(not any(i["blocking"] for i in issues), issues)


def stored_facts(facts: EmailFacts) -> dict[str, Any]:
    """The `facts` column: every field, `quoted_text` included (a person reads it there);
    amounts as exact strings, the date as ISO."""
    return facts.model_dump(mode="json")


def agent_view(facts_json: Mapping[str, Any], is_valid: bool) -> EmailFactsForAgents | None:
    """**The agent-view rule:** a privileged agent gets the facts of an email only when they
    passed the grounding check, and never its human-only fields. Invalid facts → None (a
    person handles that email). The stored JSON is validated again as `EmailFacts` (a row
    edited by hand must still fit), then cut down to `EmailFactsForAgents`."""
    if not is_valid:
        return None
    return EmailFacts.model_validate_json(json.dumps(dict(facts_json))).for_agents()


async def extract(
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    subject: str,
    body_text: str | None,
    workflow_id: str | None = None,
) -> GatewayResult[EmailFacts]:
    """One quarantined call. Raises what the gateway raises (`SchemaError`, `BudgetExceeded`,
    `ProviderUnavailable`, ...): the caller decides retry or a person."""
    return await gateway.complete(
        task=TASK,
        tenant_id=tenant_id,
        prompt=PROMPT,
        variables=variables(subject, body_text),
        schema=EmailFacts,
        ctx=CallContext(workflow_id=workflow_id, quarantined=True),
    )
