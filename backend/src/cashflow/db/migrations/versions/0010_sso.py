"""SSO: tenant_sso_config, sso_identities and their two pre-tenant lookups (phase 2.7).

`tenant_sso_config` says which identity-provider directory signs a tenant's staff in;
`sso_identities` links a user to their account there, by `(issuer, subject)`, never by email.
Both are tenant tables with forced RLS (0002). At `/auth/sso/.../start` and at the callback
no tenant is known yet, so two SECURITY DEFINER functions owned by `cashflow_lookup` return
just what's needed (docs/BLUEPRINT.md sections 4.3 and 12.2), like the password lookups (0003).

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
TABLES = ("tenant_sso_config", "sso_identities")
# Column lists (constants), not secrets or user input.
CONFIG_COLUMNS = "tenant_id, provider, issuer, allowed_email_domains"
IDENTITY_COLUMNS = "id, tenant_id, user_id, issuer, subject"

FUNCTIONS = {
    "auth_find_sso_config(text, text)": """
        CREATE FUNCTION auth_find_sso_config(p_tenant_slug text, p_provider text)
        RETURNS TABLE (tenant_id uuid, issuer text, allowed_email_domains text[])
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- A suspended or offboarded tenant has no SSO either.
            SELECT c.tenant_id, c.issuer, c.allowed_email_domains
            FROM public.tenant_sso_config AS c
            JOIN public.tenants AS t ON t.id = c.tenant_id
            WHERE t.slug = lower(p_tenant_slug)
              AND t.status = 'active'
              AND c.provider = p_provider
        $$
    """,
    "auth_find_sso_identity(text, text)": """
        CREATE FUNCTION auth_find_sso_identity(p_issuer text, p_subject text)
        RETURNS TABLE (identity_id uuid, user_id uuid, tenant_id uuid, role text,
                       is_active boolean, locked_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT i.id, u.id, u.tenant_id, u.role, u.is_active, u.locked_at
            FROM public.sso_identities AS i
            JOIN public.users AS u ON u.tenant_id = i.tenant_id AND u.id = i.user_id
            JOIN public.tenants AS t ON t.id = i.tenant_id
            WHERE i.issuer = p_issuer
              AND i.subject = p_subject
              AND t.status = 'active'
        $$
    """,
}


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "tenant_sso_config",
        sa.Column(
            "provider",
            sa.Enum(
                "entra", "google", name="sso_provider", native_enum=False, create_constraint=True
            ),
            nullable=False,
        ),
        sa.Column("issuer", sa.Text(), nullable=False),
        sa.Column("allowed_email_domains", postgresql.ARRAY(sa.Text()), nullable=False),
        *_timestamps(),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "issuer ~ '^https://[^ ]+$'", name=op.f("ck_tenant_sso_config_issuer_https")
        ),
        sa.CheckConstraint(
            "cardinality(allowed_email_domains) >= 1",
            name=op.f("ck_tenant_sso_config_has_a_domain"),
        ),
        sa.CheckConstraint(
            "provider <> 'entra' OR issuer ~ "
            r"'^https://login\.microsoftonline\.com/[0-9a-f-]{36}/v2\.0$'",
            name=op.f("ck_tenant_sso_config_entra_issuer_is_one_directory"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_tenant_sso_config_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_sso_config")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_tenant_sso_config_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id", "provider", name=op.f("uq_tenant_sso_config_tenant_id_provider")
        ),
    )
    op.create_table(
        "sso_identities",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "provider",
            sa.Enum(
                "entra",
                "google",
                name="identity_provider",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("issuer", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "length(subject) BETWEEN 1 AND 255", name=op.f("ck_sso_identities_subject_length")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_sso_identities_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name=op.f("fk_sso_identities_tenant_id_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sso_identities")),
        sa.UniqueConstraint("issuer", "subject", name=op.f("uq_sso_identities_issuer_subject")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_sso_identities_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "user_id",
            "provider",
            name=op.f("uq_sso_identities_tenant_id_user_id_provider"),
        ),
    )
    for table in TABLES:  # same isolation as every tenant table (0002)
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table}"
            f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
        )
    # Column-level grants: the lookup role reads these columns and nothing else.
    op.execute(f"GRANT SELECT ({CONFIG_COLUMNS}) ON tenant_sso_config TO cashflow_lookup")
    op.execute(f"GRANT SELECT ({IDENTITY_COLUMNS}) ON sso_identities TO cashflow_lookup")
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
    op.execute(f"REVOKE SELECT ({IDENTITY_COLUMNS}) ON sso_identities FROM cashflow_lookup")
    op.execute(f"REVOKE SELECT ({CONFIG_COLUMNS}) ON tenant_sso_config FROM cashflow_lookup")
    for table in reversed(TABLES):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.drop_table(table)
