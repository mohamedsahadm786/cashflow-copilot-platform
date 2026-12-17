"""The lookup role reads through RLS policies, not BYPASSRLS (BLUEPRINT 4.1 / 4.3, ADR-042).

Until now `cashflow_lookup` (NOLOGIN; owner of the pre-tenant SECURITY DEFINER functions)
had the BYPASSRLS attribute. On AWS RDS (and Azure Flexible Server) the bootstrap admin is not
a superuser, and PostgreSQL 16+ lets only a role that HAS BYPASSRLS create or alter a role
with it, so the cloud bootstrap could not rely on making one (open question 11, answered in
the 6.6 live run). One model everywhere instead: the role has **no** BYPASSRLS, and every
RLS-protected table its functions read or write gets one extra permissive policy
`lookup_definer ... TO cashflow_lookup USING (true)`. Policies are OR-ed, so for that role the
table is visible; for every other role nothing changes (`tenant_isolation` still applies).

Why `USING (true)` is safe: nobody can log in as `cashflow_lookup` (NOLOGIN), the migrator
holds it `WITH INHERIT FALSE` (it never gets these rights), and the only way to run code as
it is one of its fixed-search_path SECURITY DEFINER functions. What it may touch is still
capped by its column-level GRANTs (0002-0027): a policy decides *which rows*, never *which
columns or commands*. That is exactly what BYPASSRLS gave it, now visible in `pg_policies`.

The table list, derived from the function bodies of every function owned by the role
(and equal to the tables it holds GRANTs on; `test_rls.py` checks that equality):

  table               functions                                              commands
  tenants             all of them (the `status = 'active'` join)             SELECT
  users               auth_find_local_user (0003), auth_find_sso_identity     SELECT
  refresh_tokens      auth_find_refresh_token (0003)                         SELECT
  tenant_sso_config   auth_find_sso_config (0010)                            SELECT
  sso_identities      auth_find_sso_identity (0010)                          SELECT
  connections         mail_find_connection (0011), einvoice_find_connection  SELECT
  mcp_auth_codes      mcp_find_auth_code (0024)                              SELECT
  mcp_refresh_tokens  mcp_find_refresh_token (0024)                          SELECT
  outbox              outbox_dispatch (0008: FOR UPDATE + UPDATE),           ALL
                      event_deliveries_claim (0008/0027: SELECT)
  event_deliveries    outbox_dispatch (INSERT), event_deliveries_claim       ALL
                      (FOR UPDATE + UPDATE ... RETURNING)

`ALL` on the two event tables: a row lock (`FOR UPDATE`) and `UPDATE` need the UPDATE policy,
`RETURNING` the SELECT one, the dispatcher's insert the INSERT one; one policy covers them
and the GRANTs still allow no DELETE and only the listed columns.

An existing database whose role still has BYPASSRLS: the migrator is not allowed to change
that attribute (PostgreSQL 16+), so the upgrade tries and, if refused, only prints a NOTICE;
`deploy/compose/postgres/create-lookup-role.sh` (as the superuser) removes it.
`test_rls.py` fails while the role still has it, so the policies are what the tests prove.

Revision ID: 0029
Revises: 0028
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0029"
down_revision: str | Sequence[str] | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "cashflow_lookup"
POLICY = "lookup_definer"

# table -> the one command the policy covers (see the docstring's table).
TABLES = {
    "tenants": "SELECT",
    "users": "SELECT",
    "refresh_tokens": "SELECT",
    "tenant_sso_config": "SELECT",
    "sso_identities": "SELECT",
    "connections": "SELECT",
    "mcp_auth_codes": "SELECT",
    "mcp_refresh_tokens": "SELECT",
    "outbox": "ALL",
    "event_deliveries": "ALL",
}

DROP_BYPASSRLS = f"""
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}' AND rolbypassrls) THEN
    BEGIN
      ALTER ROLE {ROLE} NOBYPASSRLS;
    EXCEPTION WHEN insufficient_privilege THEN
      -- No percent sign in this message: the driver would read it as a placeholder.
      RAISE NOTICE USING MESSAGE = '{ROLE} still has BYPASSRLS and ' || current_user
        || ' may not remove it: run deploy/compose/postgres/create-lookup-role.sh as the superuser';
    END;
  END IF;
END
$$
"""


def upgrade() -> None:
    for table, command in TABLES.items():
        # WITH CHECK only where a write is possible (a SELECT policy may not have one).
        check = " WITH CHECK (true)" if command == "ALL" else ""
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(
            f"CREATE POLICY {POLICY} ON {table} AS PERMISSIVE FOR {command} TO {ROLE}"
            f" USING (true){check}"
        )
    op.execute(DROP_BYPASSRLS)


def downgrade() -> None:
    # The attribute is not given back: only the infrastructure (a superuser) can grant it,
    # and an older revision's lookups then work only where that infrastructure did.
    for table in reversed(TABLES):
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
