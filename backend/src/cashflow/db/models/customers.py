"""Customers and invoices, copied from the ERP/CRM (docs/BLUEPRINT.md section 5.3)."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import (
    Base,
    CreatedAt,
    Currency,
    Money,
    TenantFk,
    Timestamp,
    UpdatedAt,
    UuidPk,
    db_enum,
)
from cashflow.db.enums import (
    ArTaskKind,
    ArTaskStatus,
    ContactRole,
    ContactSource,
    InvoiceStatus,
    Language,
    Role,
)


class Customer(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "customers"
    __table_args__ = (
        # Lets other tables reference (tenant_id, customer_id): the composite FK target.
        UniqueConstraint("tenant_id", "id"),
        # One row per ERP customer per tenant; the ERP sync upserts on this (phase 1.6).
        UniqueConstraint("tenant_id", "erp_id"),
        # A parent must belong to the SAME tenant: (tenant_id, parent_customer_id) has to
        # exist as (tenant_id, id). A plain FK on parent_customer_id alone would accept a
        # parent from another tenant.
        ForeignKeyConstraint(
            ["tenant_id", "parent_customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        Index(None, "tenant_id", "parent_customer_id"),  # every FK is indexed
        # Fuzzy payer-name search for cash matching (phase 1.8), using pg_trgm.
        Index(
            "ix_customers_name_trgm",
            "name_normalised",
            postgresql_using="gin",
            postgresql_ops={"name_normalised": "gin_trgm_ops"},
        ),
        # 4.0: the CRM links its accounts by this code (Salesforce `Cashflow_Customer_Code__c`).
        # Not unique: an ERP may repeat a reference; a code that matches two customers links
        # neither (the CRM sync counts it as unlinked).
        Index(None, "tenant_id", "code"),
        CheckConstraint("code IS NULL OR length(code) BETWEEN 1 AND 64", name="code_length"),
        CheckConstraint("trn IS NULL OR trn ~ '^[0-9]{15}$'", name="trn_format"),
        CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="terms_range"),
    )

    erp_id: Mapped[str] = mapped_column(Text)
    # The ERP's own reference for the customer (Odoo `ref`; the corpus `code`, e.g.
    # "alnoormedical"), synced from 4.0. NULL when the ERP has none.
    code: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    name_normalised: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    trn: Mapped[str | None] = mapped_column(Text)  # UAE tax registration number, 15 digits
    parent_customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    preferred_language: Mapped[Language] = mapped_column(
        db_enum(Language, "preferred_language"), server_default=Language.EN.value
    )


class Contact(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """A person at a customer. **This table is the outbound e-mail allowlist** (section 5.3)."""

    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # Also serves as the index for the customer FK (it starts with the FK columns).
        UniqueConstraint("tenant_id", "customer_id", "email"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("email = lower(email) AND email LIKE '%_@_%'", name="email_format"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text)
    role: Mapped[ContactRole] = mapped_column(db_enum(ContactRole, "contact_role"))
    # NULL = use the customer's preferred language.
    preferred_language: Mapped[Language | None] = mapped_column(
        db_enum(Language, "contact_language")
    )
    source: Mapped[ContactSource] = mapped_column(db_enum(ContactSource, "contact_source"))
    is_allowlisted: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Invoice(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """An invoice copied from the ERP. Amounts are VAT-inclusive (what the customer pays)."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "erp_id"),
        UniqueConstraint("tenant_id", "number"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        Index(None, "tenant_id", "customer_id"),
        Index(None, "tenant_id", "status"),  # open-invoice queues and matching candidates
        Index(None, "tenant_id", "due_date"),  # aging and dunning
        # The money invariant: never negative, never more than the invoice (section 5.4).
        CheckConstraint("open_amount BETWEEN 0 AND total_amount", name="open_amount_range"),
        CheckConstraint("total_amount > 0", name="total_positive"),
        CheckConstraint("status <> 'paid' OR open_amount = 0", name="paid_means_nothing_open"),
        CheckConstraint("due_date >= issue_date", name="due_after_issue"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    erp_id: Mapped[str] = mapped_column(Text)
    number: Mapped[str] = mapped_column(Text)
    issue_date: Mapped[dt.date] = mapped_column(Date)
    due_date: Mapped[dt.date] = mapped_column(Date)
    currency: Mapped[Currency] = mapped_column(server_default="AED")
    total_amount: Mapped[Money]
    open_amount: Mapped[Money]
    status: Mapped[InvoiceStatus] = mapped_column(
        db_enum(InvoiceStatus, "invoice_status"), server_default=InvoiceStatus.OPEN.value
    )
    erp_updated_at: Mapped[Timestamp | None]


class InvoiceLine(UuidPk, TenantFk, CreatedAt, Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "invoice_id", "line_no"),
        # Lines belong to their invoice: deleting the invoice deletes its lines.
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            ["invoices.tenant_id", "invoices.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("line_no >= 1", name="line_no_positive"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("vat_rate BETWEEN 0 AND 1", name="vat_rate_range"),
    )

    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    line_no: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text)
    # 3 decimals, like Odoo's default unit-of-measure precision (e.g. 2.5 kg, 0.125 m³).
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    unit_price: Mapped[Money]
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4))  # UAE standard: 0.0500
    line_total: Mapped[Money]


class ArTask(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """The AR team's to-do list (section 5.3)."""

    __tablename__ = "ar_tasks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # invoice_id may be NULL (unmatched cash has no invoice); a NULL FK isn't checked.
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            ["invoices.tenant_id", "invoices.id"],
            ondelete="RESTRICT",
        ),
        Index(None, "tenant_id", "invoice_id"),
        Index(None, "tenant_id", "status"),  # a queue (section 4.4)
    )

    kind: Mapped[ArTaskKind] = mapped_column(db_enum(ArTaskKind, "ar_task_kind"))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    status: Mapped[ArTaskStatus] = mapped_column(
        db_enum(ArTaskStatus, "ar_task_status"), server_default=ArTaskStatus.OPEN.value
    )
    assignee_role: Mapped[Role | None] = mapped_column(db_enum(Role, "assignee_role"))
