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
