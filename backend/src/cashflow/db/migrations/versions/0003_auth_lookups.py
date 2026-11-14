"""Auth lookups: find a local user and a refresh token before the tenant is known.

At login and at refresh, the request carries no tenant yet, so row-level security would
hide every user and every token. Two SECURITY DEFINER functions owned by `cashflow_lookup`
(docs/BLUEPRINT.md section 4.3) return just the columns needed to continue; everything
after that (rotation, revocation, last_login_at, locking) runs inside a tenant transaction.

Also adds `users.locked_at` (login limit L3, section 12.3).

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Column lists (constants), not secrets or user input.
USER_COLUMNS = "id, tenant_id, email, role, password_hash, is_active, locked_at"
TOKEN_COLUMNS = "id, tenant_id, user_id, token_hash, family_id, expires_at, revoked_at, replaced_by"

FUNCTIONS = {
    "auth_find_local_user(text, text)": """
        CREATE FUNCTION auth_find_local_user(p_tenant_slug text, p_email text)
        RETURNS TABLE (user_id uuid, tenant_id uuid, role text, password_hash text,
                       is_active boolean, locked_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- An email is unique only per tenant, so login names the tenant too.
            -- A suspended or offboarded tenant finds nobody.
            SELECT u.id, u.tenant_id, u.role, u.password_hash, u.is_active, u.locked_at
            FROM public.users AS u
            JOIN public.tenants AS t ON t.id = u.tenant_id
            WHERE t.slug = lower(p_tenant_slug)
              AND t.status = 'active'
              AND u.email = lower(p_email)
        $$
    """,
    "auth_find_refresh_token(text)": """
        CREATE FUNCTION auth_find_refresh_token(p_token_hash text)
        RETURNS TABLE (token_id uuid, user_id uuid, tenant_id uuid, family_id uuid, state text)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT r.id, r.user_id, r.tenant_id, r.family_id,
                   CASE
                       WHEN r.revoked_at IS NOT NULL THEN 'revoked'
                       WHEN r.replaced_by IS NOT NULL THEN 'used'
                       WHEN r.expires_at <= now() THEN 'expired'
                       ELSE 'active'
                   END
            FROM public.refresh_tokens AS r
            WHERE r.token_hash = p_token_hash
        $$
    """,
}


def upgrade() -> None:
    op.add_column("users", sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))
    # Column-level grants: the lookup role reads these columns and nothing else.
    op.execute(f"GRANT SELECT ({USER_COLUMNS}) ON users TO cashflow_lookup")
    op.execute(f"GRANT SELECT ({TOKEN_COLUMNS}) ON refresh_tokens TO cashflow_lookup")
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
    op.execute(f"REVOKE SELECT ({TOKEN_COLUMNS}) ON refresh_tokens FROM cashflow_lookup")
    op.execute(f"REVOKE SELECT ({USER_COLUMNS}) ON users FROM cashflow_lookup")
    op.drop_column("users", "locked_at")
