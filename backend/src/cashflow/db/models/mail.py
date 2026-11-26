"""Emails received in a tenant's AR mailbox (docs/BLUEPRINT.md section 5.6; phase 3.1a).

One row per message per mailbox connection. The raw message (`.eml`) lives in S3 under
`tenants/{t}/email/{received date}/{sha256}.eml`; the row keeps what the rest of the app
needs without opening it again: who sent it, the subject, when, and the plain text of the
body, capped at 100 KB. That text is **untrusted** (ADR-008): it is read only by the
quarantined classifier and extractor (3.2, 3.3), never by a privileged agent. The classifier
writes `classification`, `language`, its stated confidence and `classified_by`, and moves
the row `fetched` → `classified` (or `needs_review`); the extractor (3.3) writes one
`extracted_email_facts` row and moves it `classified` → `extracted` (or `needs_review`).

Attachments are listed (name, type, size) but never opened, unpacked or run.

A message too large to fetch (over 70 MB) still gets a row, with no object, no hash and no
text, in `needs_review`, and the tenant admin a task: nothing is silently dropped.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import (
    Base,
    CreatedAt,
    Score,
    TenantFk,
    Timestamp,
    UpdatedAt,
    UuidPk,
    db_enum,
)
from cashflow.db.enums import EmailClassification, EmailLanguage, EmailStatus

# 100 KB of UTF-8 text: what the extractor reads (`cashflow.mail.limits.MAX_BODY_TEXT_BYTES`).
BODY_TEXT_MAX_BYTES = 102_400
# 3.4: full-text search over subject + body, in both configurations (English and Arabic
# stems of the same text; the query picks one). Migration 0014 writes the same expression.
_EMAIL_TEXT = "coalesce(subject, '') || ' ' || coalesce(body_text, '')"
EMAIL_TSV = (
    f"to_tsvector('english'::regconfig, {_EMAIL_TEXT})"
    f" || to_tsvector('arabic'::regconfig, {_EMAIL_TEXT})"
)


class EmailMessage(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "email_messages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # Per mailbox connection (BLUEPRINT: per tenant): two mailboxes of one tenant at two
        # providers may reuse an id; the same message fetched twice from one mailbox can't.
        UniqueConstraint("tenant_id", "connection_id", "provider_message_id"),
        # NO ACTION: a mailbox that delivered mail can't be deleted; disable it instead.
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"], ["connections.tenant_id", "connections.id"]
        ),
        Index(None, "tenant_id", "status"),  # the classify / extract / review queues
        Index("ix_email_messages_tsv", "tsv", postgresql_using="gin"),  # 3.4 search
        CheckConstraint(
            "length(provider_message_id) BETWEEN 1 AND 500", name="provider_message_id_length"
        ),
        CheckConstraint("size_bytes >= 0", name="size_not_negative"),
        CheckConstraint("sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        # The object and its hash come together; only a message too large to fetch has
        # neither, and a person must look at it.
        CheckConstraint("(object_key IS NULL) = (sha256 IS NULL)", name="object_has_hash"),
        CheckConstraint(
            "object_key IS NOT NULL OR status = 'needs_review'", name="no_object_needs_review"
        ),
        CheckConstraint(
            f"body_text IS NULL OR octet_length(body_text) <= {BODY_TEXT_MAX_BYTES}",
            name="body_text_capped",
        ),
        CheckConstraint("jsonb_typeof(attachments) = 'array'", name="attachments_is_a_list"),
        CheckConstraint(
            "classification_confidence IS NULL OR classification_confidence BETWEEN 0 AND 1",
            name="classification_confidence_range",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    provider_message_id: Mapped[str] = mapped_column(Text)
    thread_id: Mapped[str | None] = mapped_column(Text)
    # Lower-cased address; NULL when unknown (no From header, or a message too large to read).
    from_email: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text, server_default="")
    received_at: Mapped[Timestamp]
    object_key: Mapped[str | None] = mapped_column(Text)  # tenants/{t}/email/... in S3
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(Text)
    body_text: Mapped[str | None] = mapped_column(Text)
    # [{"filename": ..., "content_type": ..., "size": ...}]: metadata only.
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    language: Mapped[EmailLanguage | None] = mapped_column(db_enum(EmailLanguage, "email_language"))
    classification: Mapped[EmailClassification | None] = mapped_column(
        db_enum(EmailClassification, "email_classification")
    )
    # 3.2: the model's stated confidence (stored for a later calibration, never used for
    # routing) and who classified it: `classify_email@v1 claude-haiku-5-5`.
    classification_confidence: Mapped[Score | None]
    classified_by: Mapped[str | None] = mapped_column(Text)
    status: Mapped[EmailStatus] = mapped_column(
        db_enum(EmailStatus, "email_status"), server_default=EmailStatus.FETCHED.value
    )
    # 3.4: generated by Postgres (STORED), never written by code. Searched, never shown.
    tsv: Mapped[Any | None] = mapped_column(TSVECTOR, Computed(EMAIL_TSV, persisted=True))


class ExtractedEmailFacts(UuidPk, TenantFk, CreatedAt, Base):
    """The facts the quarantined extractor read from one email (phase 3.3; BLUEPRINT 5.6):
    the **only** form in which email content goes further (ADR-008).

    One row per email (`UNIQUE (tenant_id, email_id)`: a second extraction writes nothing).
    `facts` is the whole `EmailFacts` answer, `quoted_text` included, for the review screen;
    privileged code reads it only through `cashflow.mail.extract.agent_view`, which returns
    nothing for invalid facts and never the quoted text. `is_valid` is false when the
    grounding check found an invoice number or amount that isn't written in the email;
    `validation_errors` says which (and flags, non-blocking, invoice numbers the tenant
    doesn't have). Written once, never updated: a person's correction is a later phase's
    own record, not an edit of what the model said.
    """

    __tablename__ = "extracted_email_facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "email_id"),
        ForeignKeyConstraint(
            ["tenant_id", "email_id"],
            ["email_messages.tenant_id", "email_messages.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("schema_version >= 1", name="schema_version_positive"),
        CheckConstraint("jsonb_typeof(facts) = 'object'", name="facts_is_an_object"),
        CheckConstraint(
            "jsonb_typeof(validation_errors) = 'array'", name="validation_errors_is_a_list"
        ),
        CheckConstraint("length(extractor_model) BETWEEN 1 AND 200", name="extractor_model_length"),
    )

    email_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    schema_version: Mapped[int] = mapped_column(SmallInteger)
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)
    is_valid: Mapped[bool] = mapped_column(Boolean)
    # [{"field": "amounts", "code": "not_in_email", "values": ["99999.00"], "blocking": true}]
    validation_errors: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'")
    )
    # `extract_email_facts@v1 claude-haiku-5-5`: prompt version and model, as `classified_by`.
    extractor_model: Mapped[str] = mapped_column(Text)
