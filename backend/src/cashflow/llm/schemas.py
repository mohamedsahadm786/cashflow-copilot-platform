"""AI answer schemas (docs/BLUEPRINT.md section 13.4). Each one is what a prompt must return.

Bump `schema_version` whenever fields change: it is part of the fixture key, so old
recordings stop matching instead of replaying answers of the wrong shape.
"""

from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import Field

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
