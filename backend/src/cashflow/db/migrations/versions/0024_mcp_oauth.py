"""MCP access (phase 4.4, ADR-030): grants, authorization codes, refresh tokens.

- **`mcp_grants`**: one per "Allow" on the consent screen (user, role then, client, scopes,
  resource); also the refresh-token family (revoked with a reason).
- **`mcp_auth_codes`**: SHA-256 of the code, single use, 60 s, redirect URI + PKCE challenge.
- **`mcp_refresh_tokens`**: SHA-256, rotating, `replaced_by` (reuse detection).
- **Pre-tenant lookups `mcp_find_auth_code(hash)` / `mcp_find_refresh_token(hash)`**
  (SECURITY DEFINER, owned by `cashflow_lookup`, as 0003): the token endpoint gets a code or
  a refresh token with no tenant; these return the row's id and tenant only, and only when
  the tenant is **active**. Everything else runs in the tenant's transaction.

Every new table: forced RLS with the same `tenant_isolation` policy as the others.

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
NEW_TABLES = ("mcp_grants", "mcp_auth_codes", "mcp_refresh_tokens")
ROLES = ("tenant_admin", "controller", "analyst", "viewer")
SHA256_HEX = "'^[0-9a-f]{64}$'"
SCOPES_FORMAT = "'^mcp:(read|propose)( mcp:(read|propose))*$'"
REVOKE_REASONS = (
    "('reuse', 'code_replay', 'logout', 'role_changed', 'user_disabled', 'client_revoked')"
)
CODE_COLUMNS = "id, tenant_id, code_hash"
TOKEN_COLUMNS = "id, tenant_id, token_hash"

FUNCTIONS = {
    "mcp_find_auth_code(text)": """
        CREATE FUNCTION mcp_find_auth_code(p_code_hash text)
        RETURNS TABLE (code_id uuid, tenant_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- Only the row's id and tenant, and only for an active tenant.
            SELECT c.id, c.tenant_id
            FROM public.mcp_auth_codes AS c
            JOIN public.tenants AS t ON t.id = c.tenant_id
            WHERE c.code_hash = p_code_hash
              AND t.status = 'active'
        $$
    """,
    "mcp_find_refresh_token(text)": """
        CREATE FUNCTION mcp_find_refresh_token(p_token_hash text)
        RETURNS TABLE (token_id uuid, tenant_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT r.id, r.tenant_id
            FROM public.mcp_refresh_tokens AS r
            JOIN public.tenants AS t ON t.id = r.tenant_id
            WHERE r.token_hash = p_token_hash
              AND t.status = 'active'
        $$
    """,
}


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id"), ondelete="RESTRICT"
    )


def _grant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "grant_id"],
        ["mcp_grants.tenant_id", "mcp_grants.id"],
        name=op.f(f"fk_{table}_tenant_id_grant_id"),
        ondelete="CASCADE",
    )


def _now(name: str, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=None if nullable else sa.text("now()"),
        nullable=nullable,
    )


def _id() -> sa.Column[object]:
    return sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False)


def upgrade() -> None:
    # ---------------------------------------------------------------- grants
    t = "mcp_grants"
    op.create_table(
        t,
        _id(),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column("resource", sa.Text(), nullable=False),
        sa.Column(
            "role",
            sa.Enum(
                *ROLES,
                name="mcp_grant_role",
                native_enum=False,
                create_constraint=True,
                length=max(len(r) for r in ROLES),
            ),
            nullable=False,
        ),
        _now("revoked_at", nullable=True),
        sa.Column("revoked_reason", sa.Text(), nullable=True),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "length(client_id) BETWEEN 1 AND 100", name=op.f(f"ck_{t}_client_id_length")
        ),
        sa.CheckConstraint(f"scopes ~ {SCOPES_FORMAT}", name=op.f(f"ck_{t}_scopes_format")),
        sa.CheckConstraint(
            "length(resource) BETWEEN 1 AND 500", name=op.f(f"ck_{t}_resource_length")
        ),
        sa.CheckConstraint(
            f"revoked_reason IS NULL OR revoked_reason IN {REVOKE_REASONS}",
            name=op.f(f"ck_{t}_revoked_reason_kind"),
        ),
        sa.CheckConstraint(
            "(revoked_at IS NULL) = (revoked_reason IS NULL)",
            name=op.f(f"ck_{t}_revoked_with_reason"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name=op.f(f"fk_{t}_tenant_id_user_id"),
            ondelete="CASCADE",
        ),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_user_id"), t, ["tenant_id", "user_id"])

    # ---------------------------------------------------------------- authorization codes
    t = "mcp_auth_codes"
    op.create_table(
        t,
        _id(),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("grant_id", sa.UUID(), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("code_challenge", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now("used_at", nullable=True),
        _now("created_at"),
        sa.CheckConstraint(f"code_hash ~ {SHA256_HEX}", name=op.f(f"ck_{t}_code_hash_format")),
        sa.CheckConstraint(
            "code_challenge ~ '^[A-Za-z0-9_-]{43}$'", name=op.f(f"ck_{t}_code_challenge_format")
        ),
        sa.CheckConstraint(
            "length(redirect_uri) BETWEEN 1 AND 500", name=op.f(f"ck_{t}_redirect_uri_length")
        ),
        _grant_fk(t),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint("code_hash", name=op.f(f"uq_{t}_code_hash")),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_grant_id"), t, ["tenant_id", "grant_id"])

    # ---------------------------------------------------------------- refresh tokens
    t = "mcp_refresh_tokens"
    op.create_table(
        t,
        _id(),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("grant_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now("used_at", nullable=True),
        sa.Column("replaced_by", sa.UUID(), nullable=True),
        _now("created_at"),
        sa.CheckConstraint(f"token_hash ~ {SHA256_HEX}", name=op.f(f"ck_{t}_token_hash_format")),
        _grant_fk(t),
        sa.ForeignKeyConstraint(
            ["tenant_id", "replaced_by"],
            ["mcp_refresh_tokens.tenant_id", "mcp_refresh_tokens.id"],
            name=op.f(f"fk_{t}_tenant_id_replaced_by"),
        ),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint("token_hash", name=op.f(f"uq_{t}_token_hash")),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_grant_id"), t, ["tenant_id", "grant_id"])
    op.create_index(op.f(f"ix_{t}_tenant_id_replaced_by"), t, ["tenant_id", "replaced_by"])

    for table in NEW_TABLES:
        _rls(table)

    # ---------------------------------------------------------------- pre-tenant lookups
    op.execute(f"GRANT SELECT ({CODE_COLUMNS}) ON mcp_auth_codes TO cashflow_lookup")
    op.execute(f"GRANT SELECT ({TOKEN_COLUMNS}) ON mcp_refresh_tokens TO cashflow_lookup")
    for signature, sql in FUNCTIONS.items():
        op.execute(sql)
        op.execute(f"ALTER FUNCTION {signature} OWNER TO cashflow_lookup")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO cashflow_app")


def downgrade() -> None:
    op.execute("SET LOCAL ROLE cashflow_lookup")  # see 0002: only the owner can drop them
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("RESET ROLE")
    op.execute(f"REVOKE SELECT ({TOKEN_COLUMNS}) ON mcp_refresh_tokens FROM cashflow_lookup")
    op.execute(f"REVOKE SELECT ({CODE_COLUMNS}) ON mcp_auth_codes FROM cashflow_lookup")
    for table in reversed(NEW_TABLES):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
