"""What the CRM tells us about a customer, and the sales holds it causes (phase 4.0, ADR-021).

The CRM (Salesforce) is **read only** and **never decides who gets an email**:
- `customer_relationships`: one linked CRM account per customer (the account carries our
  customer `code` in its External ID field `Cashflow_Customer_Code__c`): the account owner
  (our salesperson), rating and type. Accounts without a code, or with a code that is not
  exactly one of our customers, are ignored (counted by the sync, never stored).
- `crm_contacts`: the people on those accounts, **for information only**. They are NOT
  `contacts` rows: the outbound allowlist and the sender gate read `contacts` (the ERP and
  master data) only, so a CRM-only address can't receive a reminder or start a dispute.
- `crm_opportunities`: the deals on those accounts. `customer_id` becomes NULL when the
  account is unlinked; `deleted_at` is set when the CRM deleted the deal.
- `sales_holds`: an open deal of at least `tenants.sales_hold_min_amount` AED closing within
  `tenants.sales_hold_window_days` of today pauses dunning for its customer (4.1 reads it
  through `cashflow.crm.holds.is_on_sales_hold`). One active hold per customer and deal.

Every table is tenant-owned with forced RLS (migration 0021), like every other.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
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
from cashflow.db.enums import SalesHoldRelease, SalesHoldStatus

CURRENCY_CHECK = "currency IS NULL OR currency ~ '^[A-Z]{3}$'"


class CustomerRelationship(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "customer_relationships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "customer_id"),  # one CRM account per customer
        UniqueConstraint("tenant_id", "connection_id", "crm_account_id"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["connections.tenant_id", "connections.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "owner_email IS NULL OR owner_email = lower(owner_email)", name="owner_email_lower"
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    crm_account_id: Mapped[str] = mapped_column(Text)  # Salesforce Account Id (18 characters)
    account_name: Mapped[str] = mapped_column(Text)
    owner_name: Mapped[str | None] = mapped_column(Text)  # our salesperson for the account
    owner_email: Mapped[str | None] = mapped_column(Text)
    rating: Mapped[str | None] = mapped_column(Text)  # Salesforce picklist: Hot / Warm / Cold
    account_type: Mapped[str | None] = mapped_column(Text)  # picklist, e.g. "Customer - Direct"
    crm_updated_at: Mapped[Timestamp]  # the account's SystemModstamp
    synced_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))


class CrmContact(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """A person on a linked CRM account. **Information only: never the allowlist.**"""

    __tablename__ = "crm_contacts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "connection_id", "crm_contact_id"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["connections.tenant_id", "connections.id"],
            ondelete="CASCADE",
        ),
        Index(None, "tenant_id", "customer_id"),
        CheckConstraint("email IS NULL OR email = lower(email)", name="email_lower"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    crm_contact_id: Mapped[str] = mapped_column(Text)
    crm_account_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    crm_updated_at: Mapped[Timestamp]


class CrmOpportunity(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "crm_opportunities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "connection_id", "crm_opportunity_id"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["connections.tenant_id", "connections.id"],
            ondelete="CASCADE",
        ),
        Index(None, "tenant_id", "customer_id"),
        CheckConstraint(CURRENCY_CHECK, name="currency_format"),
        CheckConstraint("amount IS NULL OR amount >= 0", name="amount_not_negative"),
        CheckConstraint("is_won = false OR is_closed", name="won_means_closed"),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # NULL: the deal's account is not (or no longer) linked to one of our customers.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    crm_opportunity_id: Mapped[str] = mapped_column(Text)
    crm_account_id: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    currency: Mapped[str | None] = mapped_column(String(3))  # ISO 4217; the org's if single
    stage_name: Mapped[str] = mapped_column(Text)
    close_date: Mapped[dt.date | None] = mapped_column(Date)
    is_closed: Mapped[bool] = mapped_column(Boolean)
    is_won: Mapped[bool] = mapped_column(Boolean)
    crm_updated_at: Mapped[Timestamp]
    deleted_at: Mapped[Timestamp | None]  # the CRM deleted it (recycle bin, or gone)


class SalesHold(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """One hold per customer and deal while active. The deal's figures are copied in when it
    opens (what the person saw), so the hold stays readable whatever the CRM does later."""

    __tablename__ = "sales_holds"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # The idempotency guard: one ACTIVE hold per customer and deal (a partial index, so
        # a deal can be held again after an automatic release).
        Index(
            "uq_sales_holds_one_active",
            "tenant_id",
            "customer_id",
            "opportunity_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index(None, "tenant_id", "customer_id"),
        Index(None, "tenant_id", "opportunity_id"),
        Index(None, "tenant_id", "released_by"),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "opportunity_id"],
            ["crm_opportunities.tenant_id", "crm_opportunities.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "released_by"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(status = 'released') = (released_at IS NOT NULL)"
            " AND (status = 'released') = (release_reason IS NOT NULL)",
            name="released_has_when_and_why",
        ),
        CheckConstraint(
            "release_reason IS DISTINCT FROM 'by_person'"
            " OR (released_by IS NOT NULL AND comment IS NOT NULL)",
            name="person_release_has_who_and_comment",
        ),
        CheckConstraint(
            "comment IS NULL OR length(comment) BETWEEN 1 AND 500", name="comment_length"
        ),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    opportunity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[SalesHoldStatus] = mapped_column(
        db_enum(SalesHoldStatus, "status"), server_default=SalesHoldStatus.ACTIVE.value
    )
    amount: Mapped[Money]
    currency: Mapped[Currency]
    close_date: Mapped[dt.date] = mapped_column(Date)
    opportunity_name: Mapped[str] = mapped_column(Text)
    owner_name: Mapped[str | None] = mapped_column(Text)  # "confirm with <owner>"
    opened_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    released_at: Mapped[Timestamp | None]
    release_reason: Mapped[SalesHoldRelease | None] = mapped_column(
        db_enum(SalesHoldRelease, "release_reason")
    )
    released_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    comment: Mapped[str | None] = mapped_column(Text)
