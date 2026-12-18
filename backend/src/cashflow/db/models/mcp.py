"""MCP access (phase 4.4, ADR-030; BLUEPRINT 5.1 as built): what a person allowed an MCP
client to do, and the OAuth codes and refresh tokens that carry it.

**`mcp_grants`**: one row per "Allow" on the consent screen: who (user, their role at that
moment), which client, which scopes, for which resource (the MCP server's canonical URI).
It is also the **refresh-token family**: revoking the grant (`revoked_at` + why) ends every
token of it. Revoked by: a refresh token used twice (`reuse`), an authorization code used
twice (`code_replay`), the user's logout (`logout`), a role change or a disabled user seen at
refresh (`role_changed` / `user_disabled`), the client's own revocation (`client_revoked`).
The MCP server checks the grant on every request, so a revocation takes effect at once.

**`mcp_auth_codes`**: the authorization code (only its SHA-256), single use (`used_at`),
**60 seconds** (`expires_at`), bound to the redirect URI and the PKCE S256 challenge.

**`mcp_refresh_tokens`**: rotating refresh tokens (only the SHA-256), 7 days, each used once
(`used_at`, `replaced_by`), as the web app's (1.4a).

Codes and refresh tokens arrive before the tenant is known: `mcp_find_auth_code` /
`mcp_find_refresh_token` (SECURITY DEFINER, migration 0024) return the row's id and tenant
only; everything else runs in the tenant's transaction.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, Timestamp, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import AiApp, Role

SHA256_HEX = "'^[0-9a-f]{64}$'"
SCOPES_FORMAT = "'^mcp:(read|propose)( mcp:(read|propose))*$'"
REVOKE_REASONS = (
    "('reuse', 'code_replay', 'logout', 'role_changed', 'user_disabled', 'client_revoked',"
    " 'app_disabled', 'password_reset')"
)


class McpGrant(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "mcp_grants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="CASCADE"
        ),
        Index(None, "tenant_id", "user_id"),
        CheckConstraint("length(client_id) BETWEEN 1 AND 100", name="client_id_length"),
        CheckConstraint(f"scopes ~ {SCOPES_FORMAT}", name="scopes_format"),
        CheckConstraint("length(resource) BETWEEN 1 AND 500", name="resource_length"),
        CheckConstraint(
            f"revoked_reason IS NULL OR revoked_reason IN {REVOKE_REASONS}",
            name="revoked_reason_kind",
        ),
        CheckConstraint(
            "(revoked_at IS NULL) = (revoked_reason IS NULL)", name="revoked_with_reason"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    client_id: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text)  # space-separated, e.g. "mcp:read mcp:propose"
    resource: Mapped[str] = mapped_column(Text)  # the MCP server's canonical URI (the aud)
    role: Mapped[Role] = mapped_column(db_enum(Role, "mcp_grant_role"))  # at consent time
    # 6.6c: which AI app the client is (the tenant's switch, Settings -> AI apps).
    app: Mapped[AiApp] = mapped_column(db_enum(AiApp, "mcp_grant_app"))
    revoked_at: Mapped[Timestamp | None]
    revoked_reason: Mapped[str | None] = mapped_column(Text)


class McpAuthCode(UuidPk, TenantFk, CreatedAt, Base):
    __tablename__ = "mcp_auth_codes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # Global: a code arrives before we know the tenant (the lookup function finds it).
        UniqueConstraint("code_hash"),
        ForeignKeyConstraint(
            ["tenant_id", "grant_id"], ["mcp_grants.tenant_id", "mcp_grants.id"], ondelete="CASCADE"
        ),
        Index(None, "tenant_id", "grant_id"),
        CheckConstraint(f"code_hash ~ {SHA256_HEX}", name="code_hash_format"),
        CheckConstraint("code_challenge ~ '^[A-Za-z0-9_-]{43}$'", name="code_challenge_format"),
        CheckConstraint("length(redirect_uri) BETWEEN 1 AND 500", name="redirect_uri_length"),
    )

    grant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    code_hash: Mapped[str] = mapped_column(Text)
    redirect_uri: Mapped[str] = mapped_column(Text)
    code_challenge: Mapped[str] = mapped_column(Text)  # S256 only
    expires_at: Mapped[Timestamp]
    used_at: Mapped[Timestamp | None]


class McpRefreshToken(UuidPk, TenantFk, CreatedAt, Base):
    __tablename__ = "mcp_refresh_tokens"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("token_hash"),
        ForeignKeyConstraint(
            ["tenant_id", "grant_id"], ["mcp_grants.tenant_id", "mcp_grants.id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "replaced_by"], ["mcp_refresh_tokens.tenant_id", "mcp_refresh_tokens.id"]
        ),
        Index(None, "tenant_id", "grant_id"),
        Index(None, "tenant_id", "replaced_by"),
        CheckConstraint(f"token_hash ~ {SHA256_HEX}", name="token_hash_format"),
    )

    grant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    token_hash: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[Timestamp]
    used_at: Mapped[Timestamp | None]
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
