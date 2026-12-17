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
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Identity,
    Index,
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
