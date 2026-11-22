"""Bank files and cash application (docs/BLUEPRINT.md section 5.4).

A received **credit** bank line is "the payment"; there is no separate payments table.
The money invariants (section 5.4) are enforced twice: by CHECK constraints here, and by the
apply logic with `SELECT ... FOR UPDATE` (phase 1.8), because a CHECK can't see other rows.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import (
    Base,
    CreatedAt,
    Currency,
    Money,
    Score,
    TenantFk,
    Timestamp,
    UpdatedAt,
    UuidPk,
    db_enum,
)
from cashflow.db.enums import AllocationStatus, BankFileFormat, BankLineStatus, Direction


class TenantBankAccount(UuidPk, TenantFk, CreatedAt, Base):
    """A bank account the tenant owns (phase 2.4c). A statement is loaded only if its account
    (MT940 `:25:`, camt.053 `<Acct><Id><IBAN>`, the CSV's IBAN) is one of these: a misrouted
    file or a wrong upload would otherwise load another company's money as the tenant's."""

    __tablename__ = "tenant_bank_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "iban"),
        CheckConstraint("iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'", name="iban_format"),
        CheckConstraint("label IS NULL OR length(label) BETWEEN 1 AND 100", name="label_length"),
    )

    iban: Mapped[str] = mapped_column(Text)  # upper case, no spaces
    label: Mapped[str | None] = mapped_column(Text)


class BankStatement(UuidPk, TenantFk, CreatedAt, Base):
    """One uploaded bank file; `connection_id` = the bank connection it came from (NULL for a
    manual upload)."""

    __tablename__ = "bank_statements"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # The same file twice → one statement (the upload is idempotent).
        UniqueConstraint("tenant_id", "file_sha256"),
        CheckConstraint("file_sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint("account_iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'", name="iban_format"),
        CheckConstraint("line_count >= 0", name="line_count_not_negative"),
        # NO ACTION: a connection that delivered files can't be deleted; disable it instead.
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"], ["connections.tenant_id", "connections.id"]
        ),
        Index(None, "tenant_id", "connection_id"),
    )

    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))

    file_name: Mapped[str] = mapped_column(Text)
    file_sha256: Mapped[str] = mapped_column(Text)
    object_key: Mapped[str] = mapped_column(Text)  # tenants/{tenant}/bank/... in S3
    format: Mapped[BankFileFormat] = mapped_column(db_enum(BankFileFormat, "bank_file_format"))
    account_iban: Mapped[str] = mapped_column(Text)
    statement_date: Mapped[dt.date] = mapped_column(Date)
    opening_balance: Mapped[Money]
    closing_balance: Mapped[Money]
    line_count: Mapped[int] = mapped_column(Integer)


class BankLine(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "bank_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "statement_id", "line_no"),
        ForeignKeyConstraint(
            ["tenant_id", "statement_id"],
            ["bank_statements.tenant_id", "bank_statements.id"],
            ondelete="RESTRICT",
        ),
        Index(None, "tenant_id", "status"),  # the review queue
        # The amount is always positive; `direction` says which way the money moved.
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("unapplied_amount BETWEEN 0 AND amount", name="unapplied_range"),
        # Debit lines are never matched (section 6).
        CheckConstraint(
            "direction = 'credit' OR status IN ('new', 'ignored')", name="debits_not_matched"
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
        CheckConstraint("line_no >= 1", name="line_no_positive"),
    )

    statement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    line_no: Mapped[int] = mapped_column(Integer)
    value_date: Mapped[dt.date] = mapped_column(Date)
    amount: Mapped[Money]
    currency: Mapped[Currency] = mapped_column(server_default="AED")
    direction: Mapped[Direction] = mapped_column(db_enum(Direction, "direction"))
    payer_name: Mapped[str | None] = mapped_column(Text)
    payer_account: Mapped[str | None] = mapped_column(Text)
    reference_text: Mapped[str | None] = mapped_column(Text)
    bank_ref: Mapped[str | None] = mapped_column(Text)
    status: Mapped[BankLineStatus] = mapped_column(
        db_enum(BankLineStatus, "bank_line_status"), server_default=BankLineStatus.NEW.value
    )
    # What's left of the payment after allocations; starts at the full amount (set on insert).
    unapplied_amount: Mapped[Money]


class PaymentAllocation(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """Part of a bank line applied to one invoice. One proposal = all rows with a proposal_id."""

    __tablename__ = "payment_allocations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # A proposal names each invoice once.
        UniqueConstraint("tenant_id", "proposal_id", "invoice_id"),
        ForeignKeyConstraint(
            ["tenant_id", "bank_line_id"],
            ["bank_lines.tenant_id", "bank_lines.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            ["invoices.tenant_id", "invoices.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "approved_by"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
        ),
        Index(None, "tenant_id", "bank_line_id"),
        Index(None, "tenant_id", "invoice_id"),
        Index(None, "tenant_id", "approved_by"),
        Index(None, "tenant_id", "status"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_range"),
        CheckConstraint("method ~ '^(rule:|ai:|manual$)'", name="method_format"),
        # applied_at is set exactly when the allocation is applied.
        CheckConstraint("(status = 'applied') = (applied_at IS NOT NULL)", name="applied_at_set"),
    )

    bank_line_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    proposal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    amount: Mapped[Money]
    confidence: Mapped[Score]
    method: Mapped[str] = mapped_column(Text)  # e.g. rule:reference+amount+payer (section 8.2)
    reason: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    status: Mapped[AllocationStatus] = mapped_column(
        db_enum(AllocationStatus, "allocation_status"),
        server_default=AllocationStatus.PROPOSED.value,
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    applied_at: Mapped[Timestamp | None]
