"""What we do for a customer once a person approved it (BLUEPRINT 5.5; phase 3.7).

**`credit_notes`**: one per approved credit on a dispute. The row is written `requested`
in the approval's own transaction; the `CreditNoteSaga` creates the legal document in the
ERP (`erp_id`, its `number`) with `erp_ref` = the dispute's number, the ERP-side
idempotency key: the connector looks a credit note up by it before creating one. At most
one live credit note per dispute (a partial unique index: a `cancelled` one, refused by
the ERP before anything was created, doesn't count). Never reversed by us: a failure after
the ERP created it is a task for a person (the compensation policy, BLUEPRINT 9.4).

**`outbound_messages`**: an email we may send. Drafted by code from a fixed template (no
model), addressed to an allowlisted contact of the customer, and **nothing is sent from
`draft`**: a person approves it, then `send_email` re-checks the allowlist and the daily
caps in the transaction that moves it to `sending`. One reply per dispute per template
(`UNIQUE (tenant, dispute, template)`: a retried draft writes nothing new);
`provider_message_id` is unique per tenant. `dispute_id` is NOT NULL for now: collection
cases (phase 4) relax it to "a dispute or a collection case".
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import CreditNoteStatus, OutboundStatus, ReplyLanguage


class CreditNote(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "credit_notes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.id"]),
        ForeignKeyConstraint(["tenant_id", "dispute_id"], ["disputes.tenant_id", "disputes.id"]),
        Index(None, "tenant_id", "invoice_id"),
        Index(None, "tenant_id", "dispute_id"),
        Index(None, "tenant_id", "status"),
        # One live credit note per dispute: a retry or a second approval can't add one.
        Index(
            "uq_credit_notes_live_per_dispute",
            "tenant_id",
            "dispute_id",
            unique=True,
            postgresql_where=text("status <> 'cancelled'"),
        ),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("length(reason) BETWEEN 1 AND 500", name="reason_length"),
        CheckConstraint("length(erp_ref) BETWEEN 1 AND 50", name="erp_ref_length"),
        # Created in the ERP ⇔ we hold its id (requested / cancelled: nothing there).
        CheckConstraint(
            "(erp_id IS NOT NULL) = (status NOT IN ('requested', 'cancelled'))",
            name="erp_id_iff_created",
        ),
        CheckConstraint("mls_code IS NULL OR mls_code IN ('AB', 'AP', 'RE')", name="mls_code"),
    )

    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    dispute_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[CreditNoteStatus] = mapped_column(
        db_enum(CreditNoteStatus, "credit_note_status"),
        server_default=CreditNoteStatus.REQUESTED.value,
    )
    erp_id: Mapped[str | None] = mapped_column(Text)
    erp_ref: Mapped[str] = mapped_column(Text)  # = the dispute's number (D-2026-0001)
    number: Mapped[str | None] = mapped_column(Text)  # the ERP's document number
    # The e-invoice's technical status from the ASP's MLS (AB / AP accepted, RE rejected);
    # NULL while unknown, and always when the tenant has no ASP connection (before 4.3).
    mls_code: Mapped[str | None] = mapped_column(Text)


class OutboundMessage(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "outbound_messages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "dispute_id", "template"),
        UniqueConstraint("tenant_id", "provider_message_id"),
        ForeignKeyConstraint(["tenant_id", "dispute_id"], ["disputes.tenant_id", "disputes.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "credit_note_id"], ["credit_notes.tenant_id", "credit_notes.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "to_contact_id"], ["contacts.tenant_id", "contacts.id"]),
        ForeignKeyConstraint(["tenant_id", "approved_by"], ["users.tenant_id", "users.id"]),
        ForeignKeyConstraint(["tenant_id", "edited_by"], ["users.tenant_id", "users.id"]),
        Index(None, "tenant_id", "credit_note_id"),
        Index(None, "tenant_id", "to_contact_id"),
        Index(None, "tenant_id", "approved_by"),
        Index(None, "tenant_id", "edited_by"),
        Index(None, "tenant_id", "status"),
        # The daily caps count today's sends per tenant and per address.
        Index(None, "tenant_id", "to_email", "send_started_at"),
        CheckConstraint("to_email = lower(to_email) AND to_email LIKE '%_@_%'", name="to_email"),
        CheckConstraint("length(subject) BETWEEN 1 AND 300", name="subject_length"),
        CheckConstraint("length(body) BETWEEN 1 AND 20000", name="body_length"),
        CheckConstraint("length(template) BETWEEN 1 AND 100", name="template_length"),
        CheckConstraint(
            "status NOT IN ('approved', 'sending', 'sent') OR approved_by IS NOT NULL",
            name="approved_has_approver",
        ),
        CheckConstraint(
            "status <> 'sent' OR (sent_at IS NOT NULL AND provider_message_id IS NOT NULL)",
            name="sent_has_proof",
        ),
        CheckConstraint(
            "(status = 'blocked') = (blocked_reason IS NOT NULL)", name="blocked_iff_reason"
        ),
        CheckConstraint(
            "status NOT IN ('sending', 'sent') OR send_started_at IS NOT NULL",
            name="sending_has_start",
        ),
    )

    dispute_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    credit_note_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    to_contact_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    to_email: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    language: Mapped[ReplyLanguage] = mapped_column(db_enum(ReplyLanguage, "reply_language"))
    template: Mapped[str] = mapped_column(Text)  # e.g. credit_note_reply@v1
    status: Mapped[OutboundStatus] = mapped_column(
        db_enum(OutboundStatus, "outbound_status"), server_default=OutboundStatus.DRAFT.value
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # A person who changed the drafted text is its maker: someone else must approve it.
    edited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    send_started_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    provider_message_id: Mapped[str | None] = mapped_column(Text)
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
