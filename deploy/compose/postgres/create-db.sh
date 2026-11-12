#!/bin/sh
# Create one cashflow database with the standard grants and extensions (idempotent).
# Called by init/01-roles.sh on first start. On an existing volume:
#   docker exec cashflow-postgres-1 sh /usr/local/bin/cashflow-create-db.sh cashflow_test
set -eu
db="$1"

if ! psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$db'" | grep -q 1; then
  psql -v ON_ERROR_STOP=1 -U postgres -c "CREATE DATABASE \"$db\" OWNER cashflow_migrator"
fi

psql -v ON_ERROR_STOP=1 --username postgres --dbname "$db" <<'SQL'
-- Nobody gets the default "anyone can create in public" right.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO cashflow_migrator;
GRANT USAGE ON SCHEMA public TO cashflow_app;
-- Extensions need a superuser; create them here so migrations don't have to.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
-- Whatever the migrator creates later, the app may read/write rows (never DDL).
ALTER DEFAULT PRIVILEGES FOR ROLE cashflow_migrator IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO cashflow_app;
ALTER DEFAULT PRIVILEGES FOR ROLE cashflow_migrator IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO cashflow_app;
SQL
echo "database $db ready"
