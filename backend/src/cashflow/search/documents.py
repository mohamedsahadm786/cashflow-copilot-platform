"""What text stands for a dispute or an email in search (phase 3.4).

The same function builds the text that is embedded **and** the text that full-text search
indexes for a dispute (`disputes.tsv` is written from it by `cashflow.search.index`: a
generated column can't read the customer's name from `customers`), so the two halves of
hybrid search look at one document. An email's `tsv` is a generated column over its subject
and body, the same parts as `email_document`.

**A past dispute** is our own team's record: the customer's name, the claim and the outcome
in plain words (the stored enum values are `pricing_error`, `no_action`, ...; a person's
question says "pricing error", "rejected"), then the analyst's case notes. The words are the
plain meaning of each value, fixed before the retrieval eval was first run (26 Nov 2026).

**An email** is the customer's subject and body as stored (`body_text`, untrusted). It is
indexed and embedded, never shown: search returns the email's validated facts only
(defence layer 4, `cashflow.search.hybrid`).

`content_sha256` of the text is stored with each vector: the same text is never embedded
twice by the same model (`cashflow.search.index`).
"""

from __future__ import annotations

import hashlib

from cashflow.db.enums import DisputeClaimType, DisputeOutcome

CLAIM_WORDS: dict[DisputeClaimType, str] = {
    DisputeClaimType.DAMAGED_GOODS: "damaged goods",
    DisputeClaimType.PRICING_ERROR: "pricing error",
    DisputeClaimType.QUANTITY_MISMATCH: "quantity mismatch (short delivery)",
    DisputeClaimType.DELIVERY_DELAY: "delivery delay",
    DisputeClaimType.SERVICE_QUALITY: "service quality",
    DisputeClaimType.DUPLICATE_BILLING: "duplicate billing",
    DisputeClaimType.OTHER: "other",
}
OUTCOME_WORDS: dict[DisputeOutcome | None, str] = {
    DisputeOutcome.CREDIT_NOTE: "full credit note",
    DisputeOutcome.PARTIAL_CREDIT: "partial credit note",
    DisputeOutcome.INVOICE_CORRECTION: "invoice corrected",
    DisputeOutcome.NO_ACTION: "claim rejected, no credit",
    None: "not resolved yet",
}
# The model reads at most `max_seq_length` tokens (512: ~350 English words) anyway; the cut
# keeps a 100 KB email from being tokenised in full just to be truncated.
MAX_EMAIL_CHARS = 4000


def dispute_document(
    *, customer_name: str, claim_type: DisputeClaimType, outcome: DisputeOutcome | None, notes: str
) -> str:
    return (
        f"Dispute with {customer_name}: {CLAIM_WORDS[claim_type]}. "
        f"Outcome: {OUTCOME_WORDS[outcome]}.\n{notes}"
    )


def email_document(subject: str, body_text: str | None) -> str:
    return f"{subject}\n{body_text or ''}"[:MAX_EMAIL_CHARS]


def node_document(section_no: str, title: str, text: str) -> str:
    """A contract or policy section as one chunk (3.5, the PageIndex eval's comparison): its
    number and heading, then its own text, as a heading-aware chunker would cut it."""
    return f"{section_no} {title}\n{text}"[:MAX_EMAIL_CHARS]


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
