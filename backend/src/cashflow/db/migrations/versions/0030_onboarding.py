"""Customer onboarding and AI-app connectors (6.6c, ADR-043).

- **`platform_users`**, **`platform_refresh_tokens`**, **`platform_audit_log`** (no
  tenant_id, no tenant data): our staff, their sessions, what happened outside every tenant.
  The audit table is append-only like `audit_log` (0005): no UPDATE / DELETE / TRUNCATE for
  the app role, and a trigger refusing them for everyone.
- **`user_invites`** (tenant table, forced RLS): single-use, expiring invitations; only the
  token's SHA-256. Pre-tenant lookup **`auth_find_invite(hash)`** (SECURITY DEFINER, owned by
  `cashflow_lookup`): the invitation's id and tenant, for an active tenant only. Like every
  lookup since 0029, it reads through a `lookup_definer` policy (no BYPASSRLS) and a
  column-level grant (`id, tenant_id, token_hash`).
- **`platform_list_tenants()`** (SECURITY DEFINER): the platform console's companies list:
  id, slug, name, status, residency tier, base currency, created_at. No tenant business data; the lookup
  role gets SELECT on exactly those `tenants` columns (0002 granted id, slug, status).
- **`mcp_clients`** (global): Dynamic Client Registration (RFC 7591) clients.
- **`tenants.base_currency`** (3 letters, default AED): chosen when a company is created.
- **`tenants.mcp_allowed_apps`**: the per-tenant AI-app switch (default Claude Code,
  Claude.ai, ChatGPT). **`mcp_grants.app`**: which app a grant is for (existing grants of
  `cashflow-claude-code` become `claude-code`, any other `other`); revocation reason
  `app_disabled`.

Revision ID: 0030
Revises: 0029
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | Sequence[str] | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
SHA256_HEX = "'^[0-9a-f]{64}$'"
ROLES = ("tenant_admin", "controller", "analyst", "viewer")
ACTOR_TYPES = ("user", "system", "agent", "platform")
APPS = ("claude-code", "claude-ai", "chatgpt", "other")
OLD_REASONS = (
    "('reuse', 'code_replay', 'logout', 'role_changed', 'user_disabled', 'client_revoked')"
)
NEW_REASONS = (
    "('reuse', 'code_replay', 'logout', 'role_changed', 'user_disabled', 'client_revoked',"
    " 'app_disabled')"
)
INVITE_COLUMNS = "id, tenant_id, token_hash"
TENANT_LIST_COLUMNS = (
    "name, residency_tier, base_currency, created_at"  # + id, slug, status from 0002
)

FUNCTIONS = {
    "auth_find_invite(text)": """
        CREATE FUNCTION auth_find_invite(p_token_hash text)
        RETURNS TABLE (invite_id uuid, tenant_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- Only the row's id and tenant, and only for an active tenant.
            SELECT i.id, i.tenant_id
            FROM public.user_invites AS i
            JOIN public.tenants AS t ON t.id = i.tenant_id
            WHERE i.token_hash = p_token_hash
              AND t.status = 'active'
        $$
    """,
    "platform_list_tenants()": """
        CREATE FUNCTION platform_list_tenants()
        RETURNS TABLE (tenant_id uuid, slug text, name text, status text,
                       residency_tier text, base_currency text, created_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- The companies list: who they are, never what they hold.
            SELECT t.id, t.slug, t.name, t.status::text, t.residency_tier::text,
                   t.base_currency::text, t.created_at
            FROM public.tenants AS t
            ORDER BY t.created_at DESC, t.slug
        $$
    """,
}


def _enum(name: str, values: tuple[str, ...]) -> sa.Enum:
    return sa.Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(v) for v in values),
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


def _append_only(table: str) -> None:
    op.execute(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM cashflow_app")
    op.execute(
        f"""
        CREATE FUNCTION {table}_refuse_change() RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $$
        BEGIN
            RAISE EXCEPTION '{table} is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table}"
        f" FOR EACH ROW EXECUTE FUNCTION {table}_refuse_change()"
    )
    op.execute(
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table}"
        f" FOR EACH STATEMENT EXECUTE FUNCTION {table}_refuse_change()"
    )


def upgrade() -> None:
    # ---------------------------------------------------------------- platform staff
    t = "platform_users"
    op.create_table(
        t,
        _id(),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column(
            "role", _enum("platform_role", ("platform_admin", "platform_support")), nullable=False
        ),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _now("last_login_at", nullable=True),
        _now("locked_at", nullable=True),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "email = lower(email) AND email LIKE '%_@_%'", name=op.f(f"ck_{t}_email_format")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("email", name=op.f(f"uq_{t}_email")),
    )

    t = "platform_refresh_tokens"
    op.create_table(
        t,
        _id(),
        sa.Column("platform_user_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("family_id", sa.UUID(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now("used_at", nullable=True),
        _now("revoked_at", nullable=True),
        sa.Column("replaced_by", sa.UUID(), nullable=True),
        _now("created_at"),
        sa.CheckConstraint(f"token_hash ~ {SHA256_HEX}", name=op.f(f"ck_{t}_token_hash_format")),
        sa.CheckConstraint("expires_at > created_at", name=op.f(f"ck_{t}_expires_after_creation")),
        sa.ForeignKeyConstraint(
            ["platform_user_id"],
            ["platform_users.id"],
            name=op.f(f"fk_{t}_platform_user_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["replaced_by"], [f"{t}.id"], name=op.f(f"fk_{t}_replaced_by")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("token_hash", name=op.f(f"uq_{t}_token_hash")),
    )
    op.create_index(op.f(f"ix_{t}_platform_user_id"), t, ["platform_user_id"])
    op.create_index(op.f(f"ix_{t}_replaced_by"), t, ["replaced_by"])
    op.create_index(op.f(f"ix_{t}_family_id"), t, ["family_id"])

    t = "platform_audit_log"
    op.create_table(
        t,
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("subject_type", sa.Text(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("seq", name=op.f(f"pk_{t}")),
    )
    op.create_index(op.f(f"ix_{t}_occurred_at"), t, ["occurred_at"])
    _append_only(t)

    # ---------------------------------------------------------------- invitations
    t = "user_invites"
    op.create_table(
        t,
        _id(),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("invited_by_type", _enum("invited_by_type", ACTOR_TYPES), nullable=False),
        sa.Column("invited_by", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now("accepted_at", nullable=True),
        _now("revoked_at", nullable=True),
        _now("created_at"),
        sa.CheckConstraint(f"token_hash ~ {SHA256_HEX}", name=op.f(f"ck_{t}_token_hash_format")),
        sa.CheckConstraint("expires_at > created_at", name=op.f(f"ck_{t}_expires_after_creation")),
        sa.CheckConstraint(
            "accepted_at IS NULL OR revoked_at IS NULL", name=op.f(f"ck_{t}_accepted_or_revoked")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name=op.f(f"fk_{t}_tenant_id_user_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{t}_tenant_id"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint("token_hash", name=op.f(f"uq_{t}_token_hash")),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_user_id"), t, ["tenant_id", "user_id"])
    op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {t}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )

    # ---------------------------------------------------------------- MCP clients (DCR)
    t = "mcp_clients"
    op.create_table(
        t,
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("client_name", sa.Text(), nullable=False),
        sa.Column("redirect_uris", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("app", _enum("mcp_client_app", APPS), nullable=False),
        sa.Column("token_endpoint_auth_method", sa.Text(), nullable=False),
        sa.Column("client_secret_hash", sa.Text(), nullable=True),
        _now("created_at"),
        sa.CheckConstraint(
            "client_id ~ '^dcr-[A-Za-z0-9_-]{16,64}$'", name=op.f(f"ck_{t}_client_id_format")
        ),
        sa.CheckConstraint(
            "length(client_name) BETWEEN 1 AND 100", name=op.f(f"ck_{t}_client_name_length")
        ),
        sa.CheckConstraint(
            "cardinality(redirect_uris) BETWEEN 1 AND 5", name=op.f(f"ck_{t}_redirect_uris_count")
        ),
        sa.CheckConstraint(
            "token_endpoint_auth_method IN ('none', 'client_secret_post', 'client_secret_basic')",
            name=op.f(f"ck_{t}_auth_method_kind"),
        ),
        sa.CheckConstraint(
            "(token_endpoint_auth_method = 'none') = (client_secret_hash IS NULL)",
            name=op.f(f"ck_{t}_secret_matches_method"),
        ),
        sa.CheckConstraint(
            f"client_secret_hash IS NULL OR client_secret_hash ~ {SHA256_HEX}",
            name=op.f(f"ck_{t}_client_secret_hash_format"),
        ),
        sa.PrimaryKeyConstraint("client_id", name=op.f(f"pk_{t}")),
    )

    # ---------------------------------------------------------------- base currency
    op.add_column(
        "tenants",
        sa.Column("base_currency", sa.String(length=3), server_default="AED", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_tenants_base_currency_format"), "tenants", "base_currency ~ '^[A-Z]{3}$'"
    )

    # ---------------------------------------------------------------- the AI-app switch
    op.add_column(
        "tenants",
        sa.Column(
            "mcp_allowed_apps",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("ARRAY['claude-code', 'claude-ai', 'chatgpt']::text[]"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_tenants_mcp_allowed_apps_known"),
        "tenants",
        "mcp_allowed_apps <@ ARRAY['claude-code', 'claude-ai', 'chatgpt', 'other']::text[]",
    )
    op.add_column(
        "mcp_grants",
        sa.Column(
            "app",
            sa.String(length=max(len(a) for a in APPS)),
            server_default="other",
            nullable=False,
        ),
    )
    # The CHECK an Enum column gets (add_column doesn't emit it: named as the model's).
    op.create_check_constraint(
        op.f("ck_mcp_grants_mcp_grant_app"),
        "mcp_grants",
        "app IN (" + ", ".join(f"'{a}'" for a in APPS) + ")",
    )
    # Existing grants: every tenant's rows (FORCE RLS binds the owner too: 0004's pattern).
    op.execute("ALTER TABLE mcp_grants NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE mcp_grants SET app = 'claude-code' WHERE client_id = 'cashflow-claude-code'")
    op.execute("ALTER TABLE mcp_grants FORCE ROW LEVEL SECURITY")
    op.alter_column("mcp_grants", "app", server_default=None)
    op.drop_constraint(op.f("ck_mcp_grants_revoked_reason_kind"), "mcp_grants", type_="check")
    op.create_check_constraint(
        op.f("ck_mcp_grants_revoked_reason_kind"),
        "mcp_grants",
        f"revoked_reason IS NULL OR revoked_reason IN {NEW_REASONS}",
    )

    # ---------------------------------------------------------------- pre-tenant lookups
    op.execute(f"GRANT SELECT ({INVITE_COLUMNS}) ON user_invites TO cashflow_lookup")
    op.execute(f"GRANT SELECT ({TENANT_LIST_COLUMNS}) ON tenants TO cashflow_lookup")
    op.execute(
        "CREATE POLICY lookup_definer ON user_invites AS PERMISSIVE FOR SELECT"
        " TO cashflow_lookup USING (true)"
    )
    for signature, sql in FUNCTIONS.items():
        op.execute(sql)
        op.execute(f"ALTER FUNCTION {signature} OWNER TO cashflow_lookup")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO cashflow_app")


def downgrade() -> None:
    op.execute("SET LOCAL ROLE cashflow_lookup")  # only the owner can drop them (0002)
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("RESET ROLE")
    op.execute("DROP POLICY lookup_definer ON user_invites")
    op.execute(f"REVOKE SELECT ({TENANT_LIST_COLUMNS}) ON tenants FROM cashflow_lookup")
    op.execute(f"REVOKE SELECT ({INVITE_COLUMNS}) ON user_invites FROM cashflow_lookup")

    op.execute("ALTER TABLE mcp_grants NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE mcp_grants SET revoked_reason = 'client_revoked'"
        " WHERE revoked_reason = 'app_disabled'"
    )
    op.execute("ALTER TABLE mcp_grants FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f("ck_mcp_grants_revoked_reason_kind"), "mcp_grants", type_="check")
    op.create_check_constraint(
        op.f("ck_mcp_grants_revoked_reason_kind"),
        "mcp_grants",
        f"revoked_reason IS NULL OR revoked_reason IN {OLD_REASONS}",
    )
    op.drop_constraint(op.f("ck_mcp_grants_mcp_grant_app"), "mcp_grants", type_="check")
    op.drop_column("mcp_grants", "app")
    op.drop_constraint(op.f("ck_tenants_mcp_allowed_apps_known"), "tenants", type_="check")
    op.drop_column("tenants", "mcp_allowed_apps")
    op.drop_constraint(op.f("ck_tenants_base_currency_format"), "tenants", type_="check")
    op.drop_column("tenants", "base_currency")

    op.drop_table("mcp_clients")
    op.execute("DROP POLICY tenant_isolation ON user_invites")
    op.drop_table("user_invites")

    op.execute("DROP TRIGGER platform_audit_log_no_truncate ON platform_audit_log")
    op.execute("DROP TRIGGER platform_audit_log_append_only ON platform_audit_log")
    op.drop_table("platform_audit_log")
    op.execute("DROP FUNCTION platform_audit_log_refuse_change()")
    op.drop_table("platform_refresh_tokens")
    op.drop_table("platform_users")
