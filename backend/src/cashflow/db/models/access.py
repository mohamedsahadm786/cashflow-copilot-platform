"""Tenants, users and access (docs/BLUEPRINT.md section 5.1)."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import CheckConstraint, Integer, Numeric, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, Money, Score, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import ResidencyTier, TenantStatus


class Tenant(UuidPk, CreatedAt, UpdatedAt, Base):
    """The one table without `tenant_id`: its own `id` is the tenant (RLS: `id = app.tenant_id`)."""

    __tablename__ = "tenants"
    __table_args__ = (
        UniqueConstraint("slug"),
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name="slug_format"),
        CheckConstraint("auto_apply_threshold BETWEEN 0.5 AND 1", name="threshold_range"),
        CheckConstraint("daily_email_cap >= 0", name="email_cap_not_negative"),
        CheckConstraint("daily_llm_budget_usd >= 0", name="llm_budget_not_negative"),
        CheckConstraint("fee_tolerance >= 0", name="fee_tolerance_not_negative"),
    )

    slug: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    status: Mapped[TenantStatus] = mapped_column(
        db_enum(TenantStatus, "tenant_status"), server_default=TenantStatus.ACTIVE.value
    )
    residency_tier: Mapped[ResidencyTier] = mapped_column(
        db_enum(ResidencyTier, "residency_tier"), server_default=ResidencyTier.GLOBAL.value
    )
    auto_apply_threshold: Mapped[Score] = mapped_column(server_default=text("0.980"))
    daily_email_cap: Mapped[int] = mapped_column(Integer, server_default=text("200"))
    daily_llm_budget_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default=text("20.00")
    )
    timezone: Mapped[str] = mapped_column(Text, server_default="Asia/Dubai")
    invoice_number_pattern: Mapped[str] = mapped_column(Text, server_default=r"INV-\d{4}-\d{4}")
    # Bank fees a customer may short-pay without it counting as a partial payment.
    fee_tolerance: Mapped[Money] = mapped_column(server_default=text("0.00"))
