"""Tenants, users and access (docs/BLUEPRINT.md section 5.1)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import (
    Base,
    CreatedAt,
    Money,
    Score,
    TenantFk,
    Timestamp,
    UpdatedAt,
    UuidPk,
    db_enum,
)
from cashflow.db.enums import (
    ActionType,
    ActorType,
    ResidencyTier,
    Role,
    SsoProvider,
    TenantStatus,
)

# A SHA-256 hex digest: what we store instead of a secret token.
SHA256_HEX = "'^[0-9a-f]{64}$'"


class Tenant(UuidPk, CreatedAt, UpdatedAt, Base):
    """The one table without `tenant_id`: its own `id` is the tenant (RLS: `id = app.tenant_id`)."""

    __tablename__ = "tenants"
    __table_args__ = (
        UniqueConstraint("slug"),
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name="slug_format"),
        CheckConstraint("auto_apply_threshold BETWEEN 0.5 AND 1", name="threshold_range"),
        # The settings tab's ranges (3.7b, approved 28 Nov 2026), held by the database too.
        CheckConstraint("daily_email_cap BETWEEN 1 AND 5000", name="email_cap_range"),
        CheckConstraint("daily_contact_email_cap BETWEEN 1 AND 10", name="contact_email_cap_range"),
        CheckConstraint("daily_llm_budget_usd >= 0", name="llm_budget_not_negative"),
        CheckConstraint("fee_tolerance >= 0", name="fee_tolerance_not_negative"),
        # The sales-hold settings (4.0): an amount > 0 up to the settings ceiling, 1-365 days.
        CheckConstraint(
            "sales_hold_min_amount > 0 AND sales_hold_min_amount <= 100000000",
            name="sales_hold_min_amount_range",
        ),
        CheckConstraint(
            "sales_hold_window_days BETWEEN 1 AND 365", name="sales_hold_window_days_range"
        ),
        # The dunning cadence (4.1): days after the due date, 1-120, strictly increasing.
        CheckConstraint(
            "dunning_friendly_day BETWEEN 1 AND 120 AND dunning_firm_day BETWEEN 1 AND 120"
            " AND dunning_final_day BETWEEN 1 AND 120 AND dunning_stop_day BETWEEN 1 AND 120"
            " AND dunning_friendly_day < dunning_firm_day"
            " AND dunning_firm_day < dunning_final_day"
            " AND dunning_final_day < dunning_stop_day",
            name="dunning_cadence",
        ),
        CheckConstraint("base_currency ~ '^[A-Z]{3}$'", name="base_currency_format"),
        CheckConstraint(
            "invoice_number_pattern_source IN ('default', 'erp', 'admin')",
            name="invoice_number_pattern_source_known",
        ),
        # 6.6c: the AI apps whose MCP clients may connect for this company.
        CheckConstraint(
            "mcp_allowed_apps <@ ARRAY['claude-code', 'claude-ai', 'chatgpt', 'other']::text[]",
            name="mcp_allowed_apps_known",
        ),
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
    # Outbound email caps per day in the tenant's time zone (defence layer 6; 3.7, approved
    # 27 Nov 2026): 500 for the whole tenant, 3 to one contact. Counted from
    # `outbound_messages` in the sending transaction (`cashflow.mail.outbound`).
    daily_email_cap: Mapped[int] = mapped_column(Integer, server_default=text("500"))
    daily_contact_email_cap: Mapped[int] = mapped_column(Integer, server_default=text("3"))
    daily_llm_budget_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), server_default=text("20.00")
    )
    timezone: Mapped[str] = mapped_column(Text, server_default="Asia/Dubai")
    invoice_number_pattern: Mapped[str] = mapped_column(Text, server_default=r"INV-\d{4}-\d{4}")
    # Where the pattern came from (P2-17, migration 0034): `default` (shipped, nobody chose
    # it), `erp` (read once from the synced invoices), `admin` (set in Settings). A sync only
    # ever replaces `default` (`cashflow.sync.erp`).
    invoice_number_pattern_source: Mapped[str] = mapped_column(Text, server_default="default")
    # Bank fees a customer may short-pay without it counting as a partial payment.
    fee_tolerance: Mapped[Money] = mapped_column(server_default=text("0.00"))
    # Strict dual approval (3.7b follow-up, migration 0019): above the dual-approval amount,
    # *both* approvers must be within their own limit. Off = a low limit may give step 1.
    # Deferred: only the approvals engine and the settings tab read it (by column), so an
    # ordinary tenant load never fetches it.
    dual_approval_strict: Mapped[bool] = mapped_column(
        Boolean, server_default=text("true"), deferred=True
    )
    # Sales hold (4.0, ADR-021; approved 29 Nov 2026): an open CRM deal of at least this many
    # AED that closes within this many days of today (UAE date) pauses dunning for the
    # customer. Deferred like the flag above: only the hold rule and the settings tab read it.
    sales_hold_min_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), server_default=text("100000.00"), deferred=True
    )
    sales_hold_window_days: Mapped[int] = mapped_column(
        Integer, server_default=text("90"), deferred=True
    )
    # The dunning cadence (4.1; approved 30 Nov 2026): reminders at +1 (friendly), +15 (firm),
    # +30 (final notice) days after the due date; at +45 automation stops and a controller
    # calls. The pre-due reminder (3 days before the due date, friendly) is off by default.
    # Deferred: only the collections engine and the settings tab read them.
    dunning_friendly_day: Mapped[int] = mapped_column(
        Integer, server_default=text("1"), deferred=True
    )
    dunning_firm_day: Mapped[int] = mapped_column(Integer, server_default=text("15"), deferred=True)
    dunning_final_day: Mapped[int] = mapped_column(
        Integer, server_default=text("30"), deferred=True
    )
    dunning_stop_day: Mapped[int] = mapped_column(Integer, server_default=text("45"), deferred=True)
    dunning_pre_due: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), deferred=True
    )
    # 6.6c: the company's base currency, chosen when it is created (platform console). Shown
    # in the console; the dashboard and limits still report in AED (ADR-043, a follow-up).
    base_currency: Mapped[str] = mapped_column(String(3), server_default="AED", deferred=True)
    # 6.6c (Settings -> AI apps): which AI apps' MCP clients may connect. Default: Claude
    # Code, Claude.ai and ChatGPT; "other" (a registered client on another allowed host) off.
    mcp_allowed_apps: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        server_default=text("ARRAY['claude-code', 'claude-ai', 'chatgpt']::text[]"),
        deferred=True,
    )


class User(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "email"),
        # Stored lower-case, so "Priya@x.ae" and "priya@x.ae" can't become two users.
        CheckConstraint("email = lower(email) AND email LIKE '%_@_%'", name="email_format"),
    )

    email: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[Role] = mapped_column(db_enum(Role, "user_role"))
    password_hash: Mapped[str | None] = mapped_column(Text)  # NULL = SSO-only user
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_login_at: Mapped[Timestamp | None]
    # Set by login limit L3 (100 failures in 24 h, section 12.3); NULL = not locked.
    locked_at: Mapped[Timestamp | None]


class TenantSsoConfig(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """Which identity provider directory signs a tenant's staff in (section 12.2, phase 2.7).

    `issuer` is the exact `iss` of that directory's ID tokens: for Entra
    `https://login.microsoftonline.com/{directory id}/v2.0` (one customer directory, so a
    user from any other directory is refused), for Google `https://accounts.google.com`
    (then `allowed_email_domains` must match the token's `hd`, the Workspace domain).
    """

    __tablename__ = "tenant_sso_config"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "provider"),  # one directory per provider per tenant
        CheckConstraint("issuer ~ '^https://[^ ]+$'", name="issuer_https"),
        CheckConstraint("cardinality(allowed_email_domains) >= 1", name="has_a_domain"),
        # Entra: the issuer names one directory (a GUID), never the multi-tenant endpoints.
        CheckConstraint(
            "provider <> 'entra' OR issuer ~ "
            r"'^https://login\.microsoftonline\.com/[0-9a-f-]{36}/v2\.0$'",
            name="entra_issuer_is_one_directory",
        ),
    )

    provider: Mapped[SsoProvider] = mapped_column(db_enum(SsoProvider, "sso_provider"))
    issuer: Mapped[str] = mapped_column(Text)
    allowed_email_domains: Mapped[list[str]] = mapped_column(ARRAY(Text))


class SsoIdentity(UuidPk, TenantFk, CreatedAt, Base):
    """A user's account at an identity provider (section 12.2). Entra: `subject` = `oid`
    (with the directory in `issuer`); Google: `subject` = `sub`. Never the email: an email
    can be renamed or reassigned, these can't (the "nOAuth" takeover class)."""

    __tablename__ = "sso_identities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # Global: an identity arrives before we know the tenant (section 4.3).
        UniqueConstraint("issuer", "subject"),
        UniqueConstraint("tenant_id", "user_id", "provider"),  # one account per provider
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="CASCADE"
        ),
        CheckConstraint("length(subject) BETWEEN 1 AND 255", name="subject_length"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    provider: Mapped[SsoProvider] = mapped_column(db_enum(SsoProvider, "identity_provider"))
    issuer: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    last_login_at: Mapped[Timestamp | None]


class ApprovalLimit(TenantFk, CreatedAt, UpdatedAt, Base):
    """Who may approve what, up to how much (section 7). No row = the role can't approve it."""

    __tablename__ = "approval_limits"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "role", "action_type"),
        # Money actions need a positive limit; messages have no amount. The explicit
        # IS NOT NULL matters: `NULL > 0` is NULL, and a CHECK that evaluates to NULL passes.
        CheckConstraint(
            "(action_type = 'outbound_message' AND max_amount IS NULL)"
            " OR (action_type <> 'outbound_message' AND max_amount IS NOT NULL"
            " AND max_amount > 0)",
            name="amount_matches_action",
        ),
        # 3.7b: the settings tab's ceiling (AED 100,000,000), held by the database too.
        CheckConstraint("max_amount IS NULL OR max_amount <= 100000000", name="max_amount_ceiling"),
    )

    role: Mapped[Role] = mapped_column(db_enum(Role, "limit_role"))
    action_type: Mapped[ActionType] = mapped_column(db_enum(ActionType, "limit_action_type"))
    max_amount: Mapped[Money | None]


class DualApprovalRule(TenantFk, CreatedAt, UpdatedAt, Base):
    """The tenant's optional "four eyes" rule (3.7b): above `above_amount`, two different
    people must approve an action, whatever the first one's limit (section 7). No row = off
    for that action. Only money actions: a message has no amount to compare."""

    __tablename__ = "dual_approval_rules"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "action_type"),
        CheckConstraint("action_type <> 'outbound_message'", name="money_actions_only"),
        CheckConstraint(
            "above_amount > 0 AND above_amount <= 100000000", name="above_amount_range"
        ),
    )

    action_type: Mapped[ActionType] = mapped_column(db_enum(ActionType, "dual_action_type"))
    above_amount: Mapped[Money]


class RefreshToken(UuidPk, TenantFk, CreatedAt, Base):
    """Rotating refresh tokens (section 12.1). Only the SHA-256 of the token is stored."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # Global, not per tenant: a token arrives before we know the tenant (section 4.3).
        UniqueConstraint("token_hash"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="CASCADE"
        ),
        # NO ACTION (the default): checked at the end of the statement, so deleting a user
        # cascades through the whole token chain. SET NULL would also null tenant_id.
        ForeignKeyConstraint(
            ["tenant_id", "replaced_by"], ["refresh_tokens.tenant_id", "refresh_tokens.id"]
        ),
        Index(None, "tenant_id", "user_id"),
        Index(None, "tenant_id", "replaced_by"),
        # Reuse detection revokes the whole family at once.
        Index(None, "tenant_id", "family_id"),
        CheckConstraint(f"token_hash ~ {SHA256_HEX}", name="token_hash_format"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text)
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[Timestamp]
    used_at: Mapped[Timestamp | None]
    revoked_at: Mapped[Timestamp | None]
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class IdempotencyKey(TenantFk, CreatedAt, Base):
    """One stored response per (tenant, user, key), for 24 hours (section 11.3)."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "user_id", "key"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="CASCADE"
        ),
        Index(None, "expires_at"),  # the hourly cleanup deletes expired keys
        CheckConstraint("length(key) BETWEEN 1 AND 255", name="key_length"),
        CheckConstraint(f"request_hash ~ {SHA256_HEX}", name="request_hash_format"),
        CheckConstraint("response_status BETWEEN 100 AND 599", name="http_status"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    key: Mapped[str] = mapped_column(Text)
    request_hash: Mapped[str] = mapped_column(Text)
    response_status: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    expires_at: Mapped[Timestamp] = mapped_column(
        server_default=text("now() + interval '24 hours'")
    )


class UserInvite(UuidPk, TenantFk, CreatedAt, Base):
    """An invitation to join a tenant (6.6c, ADR-043): single use, expiring (72 h by default),
    only the SHA-256 of the token stored. The link is `<PUBLIC_WEB_URL>/invite#token=...`
    (a fragment: never sent to a server, so never in an access log). The token arrives before
    the tenant is known: `auth_find_invite(hash)` (SECURITY DEFINER, migration 0030) returns the
    row's id and tenant only, for an active tenant; the rest runs in the tenant's transaction.
    `invited_by_type` user = a tenant admin; platform = the company's first admin."""

    __tablename__ = "user_invites"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("token_hash"),  # global: looked up before the tenant
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="CASCADE"
        ),
        Index(None, "tenant_id", "user_id"),
        CheckConstraint(f"token_hash ~ {SHA256_HEX}", name="token_hash_format"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("accepted_at IS NULL OR revoked_at IS NULL", name="accepted_or_revoked"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text)
    invited_by_type: Mapped[ActorType] = mapped_column(db_enum(ActorType, "invited_by_type"))
    invited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[Timestamp]
    accepted_at: Mapped[Timestamp | None]
    revoked_at: Mapped[Timestamp | None]


class PasswordReset(UuidPk, TenantFk, CreatedAt, Base):
    """A password-reset link (6.6d, OWASP Forgot Password Cheat Sheet): single use, 30
    minutes by default, only the SHA-256 of the token stored. Issuing a new one revokes the
    person's older ones. The link is `<PUBLIC_WEB_URL>/reset-password#token=...` (a fragment,
    like an invitation: never in an access log). The token arrives before the tenant is known:
    `auth_find_password_reset(hash)` (SECURITY DEFINER, migration 0031) returns the row's id
    and tenant, for an active tenant only. `requested_by` NULL = the person themselves
    ("Forgot password?"); a user id = a tenant admin's "Send reset link"."""

    __tablename__ = "password_resets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("token_hash"),  # global: looked up before the tenant
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="CASCADE"
        ),
        Index(None, "tenant_id", "user_id"),
        CheckConstraint(f"token_hash ~ {SHA256_HEX}", name="token_hash_format"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("used_at IS NULL OR revoked_at IS NULL", name="used_or_revoked"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[Timestamp]
    used_at: Mapped[Timestamp | None]
    revoked_at: Mapped[Timestamp | None]
