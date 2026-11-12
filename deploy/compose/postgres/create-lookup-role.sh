#!/bin/sh
# Create cashflow_lookup (idempotent). It can't log in; it has BYPASSRLS so that the
# SECURITY DEFINER lookup functions it owns can read across tenants (BLUEPRINT section 4.3).
# The migrator may hand functions to it (SET), but does NOT inherit its rights (INHERIT FALSE);
# BYPASSRLS is a role attribute and is never inherited anyway.
# On an existing volume:
#   MSYS_NO_PATHCONV=1 docker exec cashflow-postgres-1 sh /usr/local/bin/cashflow-create-lookup-role.sh
set -eu
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cashflow_lookup') THEN
    CREATE ROLE cashflow_lookup NOLOGIN BYPASSRLS;
  END IF;
END
$$;
GRANT cashflow_lookup TO cashflow_migrator WITH INHERIT FALSE, SET TRUE;
SQL
echo "role cashflow_lookup ready"
