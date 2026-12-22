"""AI answer schemas (docs/BLUEPRINT.md section 13.4). Each one is what a prompt must return.

Bump `schema_version` whenever fields change: it is part of the fixture key, so old
recordings stop matching instead of replaying answers of the wrong shape.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal
from typing import Annotated, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from cashflow.llm.types import AiSchema


class BankReferenceFacts(AiSchema):
    """What one bank reference says (prompt `bank_reference`, task `extract`, quarantined).

    The reference is untrusted text (CLAUDE.md), so this runs with no tools and the caller
    checks every invoice number against the tenant's own open invoices before using it.
    """

    schema_version: ClassVar[int] = 1

    invoice_refs: list[str] = Field(max_length=20)
    payer_name: str | None = Field(max_length=200)
    mentions_bank_charges: bool
    language: Literal["en", "ar", "mixed"]


# What kind of money a credit is, read from its reference (prompt `bank_reference` v2, 2.4d).
# A fixed list, so the quarantined extractor can pass it on without carrying an instruction.
PaymentKind = Literal[
    "customer_payment",  # a customer paying the seller: remittance, TT, invoice or customer named
    "refund",  # money back: tax/VAT refund, deposit refund, supplier rebate or credit note
    "bank_or_loan",  # the bank's own money: loan drawdown, deposit maturity, interest
    "internal_transfer",  # between the seller's own accounts
    "other_non_customer",  # anything else that is clearly not a customer: insurance, staff
    "unknown",  # the text doesn't say
]
NOT_A_CUSTOMER_PAYMENT: frozenset[str] = frozenset(
    {"refund", "bank_or_loan", "internal_transfer", "other_non_customer"}
)


class BankReferenceFactsV2(BankReferenceFacts):
    """v2 (phase 2.4d): v1 + `payment_kind`. In 2.4b the matcher never saw the words that say
    a credit is a VAT refund (v1 had no field for them), so a refund whose amount equalled an
    open invoice looked exactly like a customer's payment with a typo'd reference."""

    schema_version: ClassVar[int] = 2

    payment_kind: PaymentKind


class MatchAllocation(AiSchema):
    invoice_number: str = Field(max_length=40)
    amount: str = Field(pattern=r"^\d{1,13}\.\d{2}$")  # exact money as text, never a float


class MatchVerdict(AiSchema):
    """Which invoices one ambiguous payment pays (prompt `match_ambiguous`, task `reason`).

    Not quarantined: it never sees the raw bank reference, only the facts the quarantined
    `bank_reference` extractor returned and the tenant's own candidate invoices (ADR-008).
    Code checks every answer (`matching/ai.py`): each invoice must be a candidate, each
    amount at most its open amount, the total at most the payment. No allocations = "I can't
    tell", which is a valid, often correct, answer.
    """

    schema_version: ClassVar[int] = 1

    allocations: list[MatchAllocation] = Field(max_length=10)
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(max_length=400)


# The six classes of an AR email (BLUEPRINT 5.6; `db.enums.EmailClassification`, same words).
EmailClass = Literal["dispute", "remittance", "promise_to_pay", "query", "other", "spam"]


class EmailVerdict(AiSchema):
    """What kind of email this is (prompt `classify_email`, task `classify`, quarantined;
    phase 3.2).

    The email is untrusted text (ADR-008), so the call has no tools and the answer is three
    closed fields: a class from a fixed list, a language from a fixed list, a number. Nothing
    the email says can travel further through this answer than "which of six words". Extra
    keys are rejected (`AiSchema`), so an injected `"approved": true` fails validation.

    `confidence` is the model's own statement. It is stored, never used for routing: it is
    not calibrated (the 2.4b rule for every stated confidence).
    """

    schema_version: ClassVar[int] = 1

    classification: EmailClass
    language: Literal["en", "ar", "mixed"]
    confidence: float = Field(ge=0.0, le=1.0)


# ---------------------------------------------------------------- the email extractor (3.3)
# The *shape* of an invoice number, the same for every tenant: the schema is what the model
# is held to, and it is versioned with its recordings (P2-17: until schema v2 it was the demo
# seller's `INV-\d{4}-\d{4}`). Capitals, digits and `/ - .` only, 3 to 40 characters, so no
# free text travels through it. The tenant's own format is applied by code after the schema
# (`cashflow.mail.extract.fit`: a reference that isn't one of the tenant's numbers is dropped).
INVOICE_REF_PATTERN = r"^[A-Z0-9][A-Z0-9/\-.]{2,39}$"
MAX_FACT_ITEMS = 20
MAX_QUOTED_CHARS = 300
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("1000000000")  # AED 1 bn: far above any one email's amount
# Arabic-Indic (U+0660-0669) and Extended Arabic-Indic (U+06F0-06F9, Persian/Urdu) digits.
ARABIC_DIGITS = str.maketrans(
    "".join(map(chr, [*range(0x0660, 0x066A), *range(0x06F0, 0x06FA)])),
    "0123456789" * 2,
)

ClaimType = Literal[
    "damaged_goods", "pricing_error", "delivery_delay", "quantity_mismatch", "other", "none"
]
AsksFor = Literal["credit_note", "replacement", "info", "none"]
# The fields that exist for a person reading the review screen, and for nobody else.
HUMAN_ONLY_FIELDS: frozenset[str] = frozenset({"quoted_text"})


def normalise_invoice_ref(value: object) -> object:
    """`" inv-2026-0076 "` → `"INV-2026-0076"`: upper case, no whitespace, ASCII digits.
    Separators (`/`, `-`, `.`) are kept as written: `inv/2026/00001` → `INV/2026/00001`.
    Anything that is not a string is passed on unchanged, so the type check rejects it."""
    if not isinstance(value, str):
        return value
    return re.sub(r"\s+", "", value).upper().translate(ARABIC_DIGITS)


InvoiceRef = Annotated[
    str, BeforeValidator(normalise_invoice_ref), StringConstraints(pattern=INVOICE_REF_PATTERN)
]
# Money as exact 2-decimal values: a JSON `24085.0` is stored and compared as `24085.00`.
Amount = Annotated[
    Decimal,
    Field(gt=0, le=MAX_AMOUNT, decimal_places=2),
    AfterValidator(lambda d: d.quantize(CENT)),
]


class EmailFactsForAgents(BaseModel):
    """**The agent view** of one email's facts: what a privileged agent (the dispute agent,
    3.6) may read. It has no `quoted_text` field at all, and unknown keys are rejected, so
    the email's own words can't be put into it, by mistake or on purpose. Build it with
    `EmailFacts.for_agents()`, and only from facts whose grounding check passed
    (`cashflow.mail.extract.agent_view`)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    type: EmailClass
    invoice_refs: list[str]
    amounts: list[Decimal]
    claim_type: ClaimType
    quantity: int | None
    asks_for: AsksFor
    promised_pay_date: dt.date | None
    language: Literal["en", "ar", "mixed"]


class EmailFacts(AiSchema):
    """The facts of one AR email (prompt `extract_email_facts`, task `extract`, quarantined;
    phase 3.3). The **only** form in which email content goes further (ADR-008).

    Every field is closed: words from fixed lists, invoice numbers of one shape, positive
    amounts with at most 2 decimals, a count, a date. Nothing an email says can travel
    through them as an instruction. After the schema, code checks that every invoice number
    and amount is written in the email itself (`cashflow.mail.extract.check`): a value the
    model invented, or one an injection dictated that isn't in the text, makes the facts
    invalid and the email goes to a person.

    `type` is the extractor's own reading of the email's class (the classifier's six words).
    It is stored next to the classifier's answer; nothing routes on it.

    `quoted_text` is the exception, and the reason `for_agents()` exists: up to 300
    characters of the email's own words, kept **for a person** on the review screen (what
    did the customer actually write?). It is free text written by an outsider, so it never
    reaches a privileged agent: the agent view (`EmailFactsForAgents`) has no such field.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    # 2 (P2-17): `invoice_refs` of any tenant's shape (was `INV-\d{4}-\d{4}` only).
    schema_version: ClassVar[int] = 2

    type: EmailClass
    invoice_refs: list[InvoiceRef] = Field(max_length=MAX_FACT_ITEMS)
    amounts: list[Amount] = Field(max_length=MAX_FACT_ITEMS)
    claim_type: ClaimType
    quantity: int | None = Field(ge=0)
    asks_for: AsksFor
    promised_pay_date: dt.date | None
    language: Literal["en", "ar", "mixed"]
    quoted_text: str = Field(max_length=MAX_QUOTED_CHARS)  # HUMAN ONLY: see the docstring

    @field_validator("invoice_refs")
    @classmethod
    def _each_ref_once(cls, refs: list[str]) -> list[str]:
        return list(dict.fromkeys(refs))  # the first mention's order

    def for_agents(self) -> EmailFactsForAgents:
        """These facts without the human-only fields: the only shape privileged code gets."""
        return EmailFactsForAgents(**self.model_dump(exclude=set(HUMAN_ONLY_FIELDS)))


# ---------------------------------------------------------------- PageIndex (3.5)
MAX_SUMMARY_WORDS = 60
MAX_PICKS = 3
# A section of one candidate document: the outline's own handles (`D1`) and numbers (`7.3`,
# `cover`, `p2`). The pattern is the shape only; code checks the pick exists (`lookup.py`).
DOCUMENT_HANDLE_PATTERN = r"^D[1-9][0-9]?$"
SECTION_PICK_PATTERN = r"^(cover|p[1-9][0-9]{0,3}|[1-9][0-9]{0,2}(\.[0-9]{1,3}){0,5})$"


class SectionSummary(AiSchema):
    """What one contract or policy section says, in at most 60 words (prompt
    `summarize_section`, task `extract`; phase 3.5). The navigating model reads these
    instead of the sections' text. Not quarantined: the documents are the tenant's own."""

    schema_version: ClassVar[int] = 1

    summary: str = Field(min_length=1, max_length=600)

    @field_validator("summary")
    @classmethod
    def _at_most_60_words(cls, value: str) -> str:
        words = value.split()
        if not words:
            raise ValueError("the summary is empty")
        if len(words) > MAX_SUMMARY_WORDS:
            raise ValueError(f"{len(words)} words: at most {MAX_SUMMARY_WORDS}")
        return " ".join(words)


class SectionPick(AiSchema):
    document: str = Field(pattern=DOCUMENT_HANDLE_PATTERN)
    section_no: str = Field(pattern=SECTION_PICK_PATTERN)
    reason: str = Field(max_length=300)


class SectionPicks(AiSchema):
    """The sections that answer a question, best first (prompt `navigate_tree`, task
    `extract`; phase 3.5). At most 3; none = "no section answers it", a valid answer. Each
    pick is checked against the candidate trees in code (`cashflow.documents.lookup`): one
    that doesn't exist is dropped, never trusted."""

    schema_version: ClassVar[int] = 1

    picks: list[SectionPick] = Field(max_length=MAX_PICKS)


# ---------------------------------------------------------------- the dispute agent (3.6)
DisputeAction = Literal[
    "reject_claim", "full_credit", "partial_credit", "request_evidence", "escalate"
]
DISPUTE_ACTIONS: frozenset[str] = frozenset(
    {"reject_claim", "full_credit", "partial_credit", "request_evidence", "escalate"}
)
CREDIT_ACTIONS: frozenset[str] = frozenset({"full_credit", "partial_credit"})
# A handle of one of this run's evidence rows (`E1` ... `E999`), never a database id: the
# model sees handles only, and code maps each one back to its row (cashflow.disputes.agent).
EVIDENCE_HANDLE_PATTERN = r"^E[1-9][0-9]{0,2}$"
MONEY_TEXT_PATTERN = r"^\d{1,13}\.\d{2}$"
MAX_CLAIMS = 8


class DisputeClaim(AiSchema):
    """One statement of the rationale and the evidence it rests on."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    text: str = Field(min_length=1, max_length=300)
    evidence_id: str = Field(pattern=EVIDENCE_HANDLE_PATTERN)


class DisputeRecommendation(AiSchema):
    """What the dispute agent recommends (prompt `dispute_agent`, task `reason`; phase 3.6).

    Not quarantined: the agent reads validated fields only (`EmailFactsForAgents`, never the
    email's text) and the tenant's own records through read-only tools. **A recommendation,
    never an action**: a person approves or rejects it (3.7). Code checks every answer
    (`cashflow.disputes.agent.check`): each `evidence_id` must be one of this run's
    evidence handles; a credit needs an amount, at most the claimed amount and the
    invoice's open amount; any other action has none. A failed check makes the stored
    recommendation `escalate`, with the errors: never a corrected guess.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: ClassVar[int] = 1

    action: DisputeAction
    amount: str | None = Field(pattern=MONEY_TEXT_PATTERN)  # exact money as text, never a float
    rationale: str = Field(min_length=1, max_length=1200)
    claims: list[DisputeClaim] = Field(max_length=MAX_CLAIMS)


class ReminderDraft(AiSchema):
    """A collection reminder's wording (prompt `collection_reminder`, task `draft`, phase
    4.1). Not quarantined: the model reads only checked structured fields of our own rows
    (`cashflow.collections.facts.ReminderFacts`), never an email. The answer is free text,
    so **code checks every draft** (`cashflow.collections.checks`): the facts exact, the
    language, the required elements, nothing forbidden, the length, the tone. A draft that
    fails any check is replaced by the reviewed template for its step and language.

    The limits here are wider than the checks' (1,200 characters of body, 150 of subject),
    so an over-long draft is still parsed and reported as `too_long`, not lost as a schema
    error."""

    schema_version: ClassVar[int] = 1

    language: Literal["en", "ar"]
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=4000)


# ---------------------------------------------------------------- the tone judge (4.2)
TONE_CRITERIA = ("step_fit", "respect", "no_pressure", "clarity_culture")


class ToneCriterion(AiSchema):
    """One rubric criterion's verdict (`evals/collections_tone/RUBRIC.md`)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    passed: bool
    reason: str = Field(min_length=1, max_length=300)


class ToneJudgement(AiSchema):
    """A reminder's tone, judged against the four-criterion rubric (prompt `tone_judge`,
    phase 4.2). **Eval only**: no production code path calls it (ADR-028 keeps the judge out
    of the send path; a unit test checks no `cashflow` module names the prompt). The label
    is `good` only when all four criteria pass; the eval checks that rule in code rather
    than trusting the model's own `label`."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    schema_version: ClassVar[int] = 1

    step_fit: ToneCriterion
    respect: ToneCriterion
    no_pressure: ToneCriterion
    clarity_culture: ToneCriterion
    label: Literal["good", "bad"]
