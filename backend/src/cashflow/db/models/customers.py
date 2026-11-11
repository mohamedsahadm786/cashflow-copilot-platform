"""Customers and invoices, copied from the ERP/CRM (docs/BLUEPRINT.md section 5.3)."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import Language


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
        CheckConstraint("trn IS NULL OR trn ~ '^[0-9]{15}$'", name="trn_format"),
        CheckConstraint("payment_terms_days BETWEEN 0 AND 365", name="terms_range"),
    )

    erp_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    name_normalised: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    trn: Mapped[str | None] = mapped_column(Text)  # UAE tax registration number, 15 digits
    parent_customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    payment_terms_days: Mapped[int] = mapped_column(Integer)
    preferred_language: Mapped[Language] = mapped_column(
        db_enum(Language, "preferred_language"), server_default=Language.EN.value
    )
