#!/bin/sh
# Create cashflow_lookup (idempotent). It can't log in, and it has NO BYPASSRLS: the SECURITY
# DEFINER lookup functions it owns read across tenants through the `lookup_definer` RLS
# policies made for this role only (migration 0029; BLUEPRINT section 4.3). The same model as
# the cloud, where the bootstrap admin is not a superuser and can't grant BYPASSRLS.
# The migrator may hand functions to it (SET), but does NOT inherit its rights (INHERIT FALSE).
# An older volume made the role with BYPASSRLS; this removes it. On an existing volume:
#   MSYS_NO_PATHCONV=1 docker exec cashflow-postgres-1 sh /usr/local/bin/cashflow-create-lookup-role.sh
set -eu
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cashflow_lookup') THEN
    CREATE ROLE cashflow_lookup NOLOGIN;
  END IF;
END
$$;
SELECT 'ALTER ROLE cashflow_lookup NOBYPASSRLS'
  WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cashflow_lookup' AND rolbypassrls) \gexec
GRANT cashflow_lookup TO cashflow_migrator WITH INHERIT FALSE, SET TRUE;
SQL
echo "role cashflow_lookup ready"
