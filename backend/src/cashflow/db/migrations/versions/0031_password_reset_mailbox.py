"""Password reset by e-mail and the platform's own sending mailbox (6.6d, ADR-043 amendment).

- **`password_resets`** (tenant table, forced RLS): single-use, 30-minute reset links; only
  the token's SHA-256. Pre-tenant lookup **`auth_find_password_reset(hash)`** (SECURITY
  DEFINER, owned by `cashflow_lookup`): the row's id and tenant, for an active tenant only.
  Like every lookup since 0029 it reads through a `lookup_definer` policy (no BYPASSRLS) and a
  column-level grant (`id, tenant_id, token_hash`).
- **`platform_password_resets`** (no tenant): the same for our staff, read directly by the
  platform service (as `platform_refresh_tokens`): no RLS, no lookup function.
- **`platform_mailbox`** (no tenant, one row): the Gmail mailbox platform e-mails are sent
  from (`PLATFORM_MAILER=gmail`), its refresh token envelope-encrypted under a platform KMS
  context, and the daily cap's counter.
- **`mcp_grants.revoked_reason`** gains `password_reset`: a reset ends the person's MCP grants.

Revision ID: 0031
Revises: 0030
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | Sequence[str] | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
SHA256_HEX = "'^[0-9a-f]{64}$'"
OLD_REASONS = (
    "('reuse', 'code_replay', 'logout', 'role_changed', 'user_disabled', 'client_revoked',"
    " 'app_disabled')"
)
NEW_REASONS = (
    "('reuse', 'code_replay', 'logout', 'role_changed', 'user_disabled', 'client_revoked',"
    " 'app_disabled', 'password_reset')"
)
RESET_COLUMNS = "id, tenant_id, token_hash"
SIGNATURE = "auth_find_password_reset(text)"
FUNCTION = """
    CREATE FUNCTION auth_find_password_reset(p_token_hash text)
    RETURNS TABLE (reset_id uuid, tenant_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public
    AS $$
        -- Only the row's id and tenant, and only for an active tenant.
        SELECT r.id, r.tenant_id
        FROM public.password_resets AS r
        JOIN public.tenants AS t ON t.id = r.tenant_id
        WHERE r.token_hash = p_token_hash
          AND t.status = 'active'
    $$
"""


def _now(name: str, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=None if nullable else sa.text("now()"),
        nullable=nullable,
    )


def _id() -> sa.Column[object]:
    return sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False)


def _token_checks(t: str) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint(f"token_hash ~ {SHA256_HEX}", name=op.f(f"ck_{t}_token_hash_format")),
        sa.CheckConstraint("expires_at > created_at", name=op.f(f"ck_{t}_expires_after_creation")),
        sa.CheckConstraint(
            "used_at IS NULL OR revoked_at IS NULL", name=op.f(f"ck_{t}_used_or_revoked")
        ),
    ]


def upgrade() -> None:
    # ---------------------------------------------------------------- tenant users' resets
    t = "password_resets"
    op.create_table(
        t,
        _id(),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("requested_by", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now("used_at", nullable=True),
        _now("revoked_at", nullable=True),
        _now("created_at"),
        *_token_checks(t),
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

    # ---------------------------------------------------------------- staff resets
    t = "platform_password_resets"
    op.create_table(
        t,
        _id(),
        sa.Column("platform_user_id", sa.UUID(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now("used_at", nullable=True),
        _now("revoked_at", nullable=True),
        _now("created_at"),
        *_token_checks(t),
        sa.ForeignKeyConstraint(
            ["platform_user_id"],
            ["platform_users.id"],
            name=op.f(f"fk_{t}_platform_user_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("token_hash", name=op.f(f"uq_{t}_token_hash")),
    )
    op.create_index(op.f(f"ix_{t}_platform_user_id"), t, ["platform_user_id"])

    # ---------------------------------------------------------------- the platform mailbox
    t = "platform_mailbox"
    op.create_table(
        t,
        _id(),
        sa.Column("singleton", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("wrapped_data_key", sa.LargeBinary(), nullable=False),
        sa.Column("kms_key_id", sa.Text(), nullable=False),
        sa.Column("scopes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("connected_by", sa.UUID(), nullable=True),
        sa.Column("sent_on", sa.Date(), nullable=True),
        sa.Column("sent_today", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint("singleton", name=op.f(f"ck_{t}_one_row")),
        sa.CheckConstraint(
            "address = lower(address) AND address LIKE '%_@_%'",
            name=op.f(f"ck_{t}_address_format"),
        ),
        sa.CheckConstraint("sent_today >= 0", name=op.f(f"ck_{t}_sent_today_not_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("singleton", name=op.f(f"uq_{t}_singleton")),
    )

    # ---------------------------------------------------------------- MCP revocation reason
    op.drop_constraint(op.f("ck_mcp_grants_revoked_reason_kind"), "mcp_grants", type_="check")
    op.create_check_constraint(
        op.f("ck_mcp_grants_revoked_reason_kind"),
        "mcp_grants",
        f"revoked_reason IS NULL OR revoked_reason IN {NEW_REASONS}",
    )

    # ---------------------------------------------------------------- pre-tenant lookup
    op.execute(f"GRANT SELECT ({RESET_COLUMNS}) ON password_resets TO cashflow_lookup")
    op.execute(
        "CREATE POLICY lookup_definer ON password_resets AS PERMISSIVE FOR SELECT"
        " TO cashflow_lookup USING (true)"
    )
    op.execute(FUNCTION)
    op.execute(f"ALTER FUNCTION {SIGNATURE} OWNER TO cashflow_lookup")
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO cashflow_app")


def downgrade() -> None:
    op.execute("SET LOCAL ROLE cashflow_lookup")  # only the owner can drop it (0002)
    op.execute(f"DROP FUNCTION {SIGNATURE}")
    op.execute("RESET ROLE")
    op.execute("DROP POLICY lookup_definer ON password_resets")
    op.execute(f"REVOKE SELECT ({RESET_COLUMNS}) ON password_resets FROM cashflow_lookup")

    op.execute("ALTER TABLE mcp_grants NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE mcp_grants SET revoked_reason = 'user_disabled'"
        " WHERE revoked_reason = 'password_reset'"
    )
    op.execute("ALTER TABLE mcp_grants FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f("ck_mcp_grants_revoked_reason_kind"), "mcp_grants", type_="check")
    op.create_check_constraint(
        op.f("ck_mcp_grants_revoked_reason_kind"),
        "mcp_grants",
        f"revoked_reason IS NULL OR revoked_reason IN {OLD_REASONS}",
    )

    op.drop_table("platform_mailbox")
    op.drop_table("platform_password_resets")
    op.execute("DROP POLICY tenant_isolation ON password_resets")
    op.drop_table("password_resets")
