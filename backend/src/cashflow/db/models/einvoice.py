"""E-invoicing (phase 4.3, ADR-029; BLUEPRINT 5.3 as built): our submissions to the ASP and
the MLS statuses it sends back.

**`einvoice_submissions`**: one row per PINT AE document we handed to the tenant's ASP.
`document_id` is the ASP's id for it (unique per connection); a resubmission after a
rejection is a **new row** (a new document), so the history stays. `status` follows the
latest *applied* MLS (`submitted` → `received` (AB) → `accepted` (AP) | `rejected` (RE));
`mls_code` / `reason_code` / `reason_text` are that MLS's; `task_id` is the one AR task a
rejection opened (dedupe per submission). The invoice's e-invoice status is its latest
submission's; **accepted never means paid** (the 0.3 finding).

**`einvoice_status_events`**: every MLS received, applied or not (`verdict`), append-only.

**`einvoice_webhook_receipts`**: one row per `webhook-id` per tenant: a redelivery finds it
and does nothing (`replays` counts them).
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, Timestamp, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import EInvoiceStatus

MLS_CODES = "('AB', 'AP', 'RE')"
REASON_CODES = "('BV', 'BW', 'FD', 'SV')"
VERDICTS = "('applied', 'stale', 'repeat', 'conflict')"
SHA256_HEX = "'^[0-9a-f]{64}$'"


class EInvoiceSubmission(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "einvoice_submissions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "connection_id", "document_id"),
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"], ["connections.tenant_id", "connections.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "task_id"], ["ar_tasks.tenant_id", "ar_tasks.id"]),
        Index(None, "tenant_id", "invoice_id"),
        Index(None, "tenant_id", "task_id"),
        CheckConstraint("length(document_id) BETWEEN 1 AND 200", name="document_id_length"),
        CheckConstraint("length(document_number) BETWEEN 1 AND 100", name="document_number_length"),
        CheckConstraint(f"mls_code IS NULL OR mls_code IN {MLS_CODES}", name="mls_code_kind"),
        CheckConstraint(
            f"reason_code IS NULL OR reason_code IN {REASON_CODES}", name="reason_code_kind"
        ),
        CheckConstraint(
            "reason_text IS NULL OR length(reason_text) BETWEEN 1 AND 500",
            name="reason_text_length",
        ),
        CheckConstraint(f"xml_sha256 ~ {SHA256_HEX}", name="xml_sha256_format"),
        # The status follows its code: submitted ⇔ no code yet; AB / AP / RE ⇔ the others.
        CheckConstraint(
            "(status = 'submitted') = (mls_code IS NULL)"
            " AND (status <> 'received' OR mls_code = 'AB')"
            " AND (status <> 'accepted' OR mls_code = 'AP')"
            " AND (status <> 'rejected' OR mls_code = 'RE')",
            name="status_follows_code",
        ),
        CheckConstraint(
            "status = 'rejected' OR (reason_code IS NULL AND reason_text IS NULL)",
            name="reason_only_when_rejected",
        ),
        CheckConstraint(
            "(decided_at IS NOT NULL) = (status IN ('accepted', 'rejected'))",
            name="decided_iff_final",
        ),
        CheckConstraint("task_id IS NULL OR status = 'rejected'", name="task_only_when_rejected"),
    )

    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    document_id: Mapped[str] = mapped_column(Text)  # the ASP's id for the document
    document_number: Mapped[str] = mapped_column(Text)  # IBT-001 = our invoice number
    status: Mapped[EInvoiceStatus] = mapped_column(
        db_enum(EInvoiceStatus, "einvoice_status"), server_default=EInvoiceStatus.SUBMITTED.value
    )
    mls_code: Mapped[str | None] = mapped_column(Text)
    reason_code: Mapped[str | None] = mapped_column(Text)
    reason_text: Mapped[str | None] = mapped_column(Text)
    xml_sha256: Mapped[str] = mapped_column(Text)
    submitted_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    received_at: Mapped[Timestamp | None]  # the first AB
    decided_at: Mapped[Timestamp | None]  # the AP or RE that was applied
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class EInvoiceStatusEvent(UuidPk, TenantFk, Base):
    """Every MLS received for a submission (append-only), with what it did."""

    __tablename__ = "einvoice_status_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "submission_id"],
            ["einvoice_submissions.tenant_id", "einvoice_submissions.id"],
        ),
        Index(None, "tenant_id", "submission_id"),
        CheckConstraint(f"mls_code IN {MLS_CODES}", name="mls_code_kind"),
        CheckConstraint(
            f"reason_code IS NULL OR reason_code IN {REASON_CODES}", name="reason_code_kind"
        ),
        CheckConstraint(
            "reason_text IS NULL OR length(reason_text) BETWEEN 1 AND 500",
            name="reason_text_length",
        ),
        CheckConstraint(f"verdict IN {VERDICTS}", name="verdict_kind"),
        CheckConstraint("length(webhook_id) BETWEEN 1 AND 200", name="webhook_id_length"),
        CheckConstraint("length(mls_id) BETWEEN 1 AND 200", name="mls_id_length"),
    )

    submission_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    webhook_id: Mapped[str] = mapped_column(Text)
    mls_id: Mapped[str] = mapped_column(Text)
    mls_code: Mapped[str] = mapped_column(Text)
    reason_code: Mapped[str | None] = mapped_column(Text)
    reason_text: Mapped[str | None] = mapped_column(Text)
    issued_on: Mapped[dt.date | None] = mapped_column(Date)
    verdict: Mapped[str] = mapped_column(Text)
    received_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))


class EInvoiceWebhookReceipt(TenantFk, Base):
    """One per `webhook-id` per tenant (Standard Webhooks: the id is the idempotency key)."""

    __tablename__ = "einvoice_webhook_receipts"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "webhook_id"),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"], ["connections.tenant_id", "connections.id"]
        ),
        Index(None, "tenant_id", "connection_id"),
        CheckConstraint("length(webhook_id) BETWEEN 1 AND 200", name="webhook_id_length"),
        CheckConstraint(f"body_sha256 ~ {SHA256_HEX}", name="body_sha256_format"),
        CheckConstraint("replays >= 0", name="replays_non_negative"),
    )

    webhook_id: Mapped[str] = mapped_column(Text)
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    body_sha256: Mapped[str] = mapped_column(Text)
    received_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    replays: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_replay_at: Mapped[Timestamp | None]
