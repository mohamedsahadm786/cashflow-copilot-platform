"""Our own staff and the MCP clients that registered themselves (6.6c, ADR-043).

None of these tables has a `tenant_id`, and none holds tenant data:

- **`platform_users`**: the people who run the service (BLUEPRINT 5.1): `platform_admin`
  creates companies, `platform_support` sees the companies list. Never in `users`, never a
  tenant role, so no tenant endpoint accepts them (their tokens carry another audience).
- **`platform_refresh_tokens`**: their rotating refresh tokens (SHA-256 only), the same
  rotation + reuse detection as the tenant users' (12.1).
- **`platform_audit_log`**: what happened outside every tenant (a platform login, the first
  admin's bootstrap, a company created, an MCP client registered). Append-only like
  `audit_log` (grants + trigger). What a platform admin does INSIDE a tenant (the company
  created, its first invitation) is also written to that tenant's own hash-chained audit log.
- **`mcp_clients`**: OAuth clients registered through Dynamic Client Registration
  (RFC 7591), only for redirect URIs on the allowed AI-app hosts. A confidential client's
  secret is stored as its SHA-256 (32 random bytes: nothing to guess, as a refresh token).
- **`platform_password_resets`** (6.6d): staff password-reset links (SHA-256 only).
- **`platform_mailbox`** (6.6d): the one Gmail mailbox platform e-mails are sent from
  (`gmail.send` only), its refresh token sealed under a platform KMS context.
- **`platform_user_mfa`** + **`platform_mfa_recovery_codes`** (P3-22a, ADR-045): each staff
  member's TOTP secret (sealed with KMS under a platform context bound to that person) and
  their 10 single-use recovery codes (Argon2id hashes only).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, Timestamp, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import AiApp, PlatformRole

SHA256_HEX = "'^[0-9a-f]{64}$'"
AUTH_METHODS = "('none', 'client_secret_post', 'client_secret_basic')"


class PlatformUser(UuidPk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "platform_users"
    __table_args__ = (
        UniqueConstraint("email"),
        CheckConstraint("email = lower(email) AND email LIKE '%_@_%'", name="email_format"),
    )

    email: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[PlatformRole] = mapped_column(db_enum(PlatformRole, "platform_role"))
    password_hash: Mapped[str] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_login_at: Mapped[Timestamp | None]
    locked_at: Mapped[Timestamp | None]


class PlatformRefreshToken(UuidPk, CreatedAt, Base):
    __tablename__ = "platform_refresh_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        ForeignKeyConstraint(["platform_user_id"], ["platform_users.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["replaced_by"], ["platform_refresh_tokens.id"]),
        Index(None, "platform_user_id"),
        Index(None, "replaced_by"),
        Index(None, "family_id"),
        CheckConstraint(f"token_hash ~ {SHA256_HEX}", name="token_hash_format"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
    )

    platform_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text)
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[Timestamp]
    used_at: Mapped[Timestamp | None]
    revoked_at: Mapped[Timestamp | None]
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class PlatformPasswordReset(UuidPk, CreatedAt, Base):
    """6.6d: a staff member's password-reset link (`/platform/reset-password#token=...`):
    single use, 30 minutes by default, only the SHA-256 stored; a new one revokes the older
    ones. No tenant, so no RLS and no lookup function: the platform service reads it directly
    (as `platform_refresh_tokens`)."""

    __tablename__ = "platform_password_resets"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        ForeignKeyConstraint(["platform_user_id"], ["platform_users.id"], ondelete="CASCADE"),
        Index(None, "platform_user_id"),
        CheckConstraint(f"token_hash ~ {SHA256_HEX}", name="token_hash_format"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        CheckConstraint("used_at IS NULL OR revoked_at IS NULL", name="used_or_revoked"),
    )

    platform_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[Timestamp]
    used_at: Mapped[Timestamp | None]
    revoked_at: Mapped[Timestamp | None]


class PlatformMailbox(UuidPk, CreatedAt, UpdatedAt, Base):
    """6.6d: the ONE Gmail mailbox platform e-mails are sent from (`PLATFORM_MAILER=gmail`),
    connected by a platform admin in the console with the `gmail.send` scope only. The
    refresh token is envelope-encrypted like a connection secret, but under a PLATFORM
    context (`platform_mail_context()`), never a tenant's. `singleton` (always true, unique)
    keeps it to one row: a reconnect replaces it. `sent_on` + `sent_today` are the daily cap's
    counter (one atomic UPDATE per send). The address lives only in this row, never in Git."""

    __tablename__ = "platform_mailbox"
    __table_args__ = (
        UniqueConstraint("singleton"),
        CheckConstraint("singleton", name="one_row"),
        CheckConstraint("address = lower(address) AND address LIKE '%_@_%'", name="address_format"),
        CheckConstraint("sent_today >= 0", name="sent_today_not_negative"),
    )

    singleton: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    address: Mapped[str] = mapped_column(Text)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    wrapped_data_key: Mapped[bytes] = mapped_column(LargeBinary)
    kms_key_id: Mapped[str] = mapped_column(Text)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    connected_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    sent_on: Mapped[dt.date | None] = mapped_column(Date)
    sent_today: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)


class PlatformUserMfa(CreatedAt, UpdatedAt, Base):
    """P3-22a (ADR-045): one row per staff member who started enrolling. `enrolled_at` NULL =
    enrolment started but no code confirmed yet (the secret isn't usable for sign-in).
    `last_step` is the last accepted 30-second step: a code of that step or an earlier one is
    never accepted again (RFC 6238 section 5.2). `failed_count` wrong codes in a row; the 5th
    sets `locked_until` (15 minutes) and starts the count again. A platform admin's reset
    deletes the row (and, by the foreign key, the recovery codes)."""

    __tablename__ = "platform_user_mfa"
    __table_args__ = (
        ForeignKeyConstraint(["platform_user_id"], ["platform_users.id"], ondelete="CASCADE"),
        CheckConstraint("failed_count >= 0", name="failed_count_not_negative"),
        CheckConstraint("last_step IS NULL OR last_step >= 0", name="last_step_not_negative"),
        CheckConstraint("enrolled_at IS NOT NULL OR last_step IS NULL", name="step_after_enrol"),
    )

    platform_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    wrapped_data_key: Mapped[bytes] = mapped_column(LargeBinary)
    kms_key_id: Mapped[str] = mapped_column(Text)
    enrolled_at: Mapped[Timestamp | None]
    last_step: Mapped[int | None] = mapped_column(BigInteger)
    failed_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[Timestamp | None]


class PlatformMfaRecoveryCode(UuidPk, CreatedAt, Base):
    """P3-22a: a single-use recovery code (Argon2id hash only; shown once at enrolment)."""

    __tablename__ = "platform_mfa_recovery_codes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["platform_user_id"], ["platform_user_mfa.platform_user_id"], ondelete="CASCADE"
        ),
        Index(None, "platform_user_id"),
        CheckConstraint("code_hash LIKE '$argon2id$%'", name="code_hash_format"),
    )

    platform_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    code_hash: Mapped[str] = mapped_column(Text)
    used_at: Mapped[Timestamp | None]


class PlatformAuditLog(Base):
    """Append-only (migration 0030: no UPDATE / DELETE grant, and a trigger for everyone)."""

    __tablename__ = "platform_audit_log"
    __table_args__ = (Index(None, "occurred_at"),)

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    occurred_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # NULL: anonymous
    action: Mapped[str] = mapped_column(Text)
    subject_type: Mapped[str] = mapped_column(Text)
    subject_id: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))


class McpClient(CreatedAt, Base):
    __tablename__ = "mcp_clients"
    __table_args__ = (
        CheckConstraint("client_id ~ '^dcr-[A-Za-z0-9_-]{16,64}$'", name="client_id_format"),
        CheckConstraint("length(client_name) BETWEEN 1 AND 100", name="client_name_length"),
        CheckConstraint("cardinality(redirect_uris) BETWEEN 1 AND 5", name="redirect_uris_count"),
        CheckConstraint(f"token_endpoint_auth_method IN {AUTH_METHODS}", name="auth_method_kind"),
        # A public client has no secret; a confidential one always has its hash.
        CheckConstraint(
            "(token_endpoint_auth_method = 'none') = (client_secret_hash IS NULL)",
            name="secret_matches_method",
        ),
        CheckConstraint(
            f"client_secret_hash IS NULL OR client_secret_hash ~ {SHA256_HEX}",
            name="client_secret_hash_format",
        ),
    )

    client_id: Mapped[str] = mapped_column(Text, primary_key=True)
    client_name: Mapped[str] = mapped_column(Text)
    redirect_uris: Mapped[list[str]] = mapped_column(ARRAY(Text))
    app: Mapped[AiApp] = mapped_column(db_enum(AiApp, "mcp_client_app"))
    token_endpoint_auth_method: Mapped[str] = mapped_column(Text)
    client_secret_hash: Mapped[str | None] = mapped_column(Text)
