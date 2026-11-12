"""RLS tenancy: row-level security on every tenant table (docs/BLUEPRINT.md section 4.2).

Every tenant table gets ENABLE + FORCE ROW LEVEL SECURITY and one `tenant_isolation`
policy: a row is visible and writable only when its tenant_id equals the transaction's
`app.tenant_id`. Not set → `current_setting(..., true)` is NULL → no row matches (fail closed).

FORCE also binds the table owner (cashflow_migrator), so even a misconfigured process that
connects as the owner can't read across tenants. The few cross-tenant lookups (section 4.3)
are SECURITY DEFINER functions owned by `cashflow_lookup` (NOLOGIN, BYPASSRLS), each
returning only the columns it needs.

The table list is frozen here on purpose (a migration must not import today's models).
`tests/integration/test_rls.py` fails if a later table with tenant_id is missing RLS.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = (
    "users",
    "approval_limits",
    "refresh_tokens",
    "idempotency_keys",
    "customers",
    "contacts",
    "invoices",
    "invoice_lines",
    "ar_tasks",
    "bank_statements",
    "bank_lines",
    "payment_allocations",
    "approvals",
    "audit_log",
    "outbox",
    "inbox",
)

# NULLIF: an empty string (e.g. after `SET app.tenant_id = ''`) must also mean "no tenant",
# not a cast error.
CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table}"
            f" USING (tenant_id = {CURRENT_TENANT})"
            f" WITH CHECK (tenant_id = {CURRENT_TENANT})"
        )

    # The tenants table: its own id is the tenant.
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenants"
        f" USING (id = {CURRENT_TENANT}) WITH CHECK (id = {CURRENT_TENANT})"
    )

    # ---- cross-tenant lookups (section 4.3), owned by the BYPASSRLS role cashflow_lookup.
    # The new owner needs CREATE on the schema to own functions in it.
    op.execute("GRANT USAGE, CREATE ON SCHEMA public TO cashflow_lookup")
    # Column-level grant: the lookup role can read these three columns and nothing else.
    op.execute("GRANT SELECT (id, slug, status) ON tenants TO cashflow_lookup")
    op.execute(
        """
        CREATE FUNCTION platform_list_active_tenants()
        RETURNS TABLE (tenant_id uuid, slug text)
        LANGUAGE sql STABLE SECURITY DEFINER
        -- A fixed search_path: a SECURITY DEFINER function must not resolve names through
        -- a schema the caller controls (the classic privilege-escalation trick).
        SET search_path = pg_catalog, public
        AS $$
            SELECT t.id, t.slug FROM public.tenants AS t
            WHERE t.status = 'active'
            ORDER BY t.slug
        $$
        """
    )
    op.execute("ALTER FUNCTION platform_list_active_tenants() OWNER TO cashflow_lookup")
    op.execute("REVOKE ALL ON FUNCTION platform_list_active_tenants() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION platform_list_active_tenants() TO cashflow_app")


def downgrade() -> None:
    # The migrator may SET ROLE to the function's owner but doesn't inherit its rights
    # (INHERIT FALSE), so it drops the function as that owner.
    op.execute("SET LOCAL ROLE cashflow_lookup")
    op.execute("DROP FUNCTION platform_list_active_tenants()")
    op.execute("RESET ROLE")
    op.execute("REVOKE SELECT (id, slug, status) ON tenants FROM cashflow_lookup")
    op.execute("REVOKE USAGE, CREATE ON SCHEMA public FROM cashflow_lookup")
    for table in (*TENANT_TABLES, "tenants"):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
