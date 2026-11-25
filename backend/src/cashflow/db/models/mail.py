"""Emails received in a tenant's AR mailbox (docs/BLUEPRINT.md section 5.6; phase 3.1a).

One row per message per mailbox connection. The raw message (`.eml`) lives in S3 under
`tenants/{t}/email/{received date}/{sha256}.eml`; the row keeps what the rest of the app
needs without opening it again: who sent it, the subject, when, and the plain text of the
body, capped at 100 KB. That text is **untrusted** (ADR-008): it is read only by the
quarantined classifier and extractor (3.2, 3.3), never by a privileged agent. The classifier
writes `classification`, `language`, its stated confidence and `classified_by`, and moves
the row `fetched` → `classified` (or `needs_review`).

Attachments are listed (name, type, size) but never opened, unpacked or run.

A message too large to fetch (over 70 MB) still gets a row, with no object, no hash and no
text, in `needs_review`, and the tenant admin a task: nothing is silently dropped.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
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
