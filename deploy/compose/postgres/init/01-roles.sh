#!/bin/sh
# Runs once, when the Postgres data volume is empty (docker-entrypoint-initdb.d).
# Creates the two roles from docs/BLUEPRINT.md §4.1 and two databases:
#   cashflow       the dev database
#   cashflow_test  for integration tests; they drop every table in it (migration down/up)
# Roles:
#   cashflow_migrator  owns every table; used only by Alembic
#   cashflow_app       the application; NO BYPASSRLS, so row-level security always applies
#   cashflow_lookup    NOLOGIN, no BYPASSRLS; only OWNS the few SECURITY DEFINER lookup functions
#                      (BLUEPRINT section 4.3); they read through its own RLS policies (0029).
# (cashflow_debezium is added in phase 5.2, when Debezium arrives.)
# To add the test database to an existing volume, run deploy/compose/postgres/create-db.sh (see its header).
set -eu

psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
  -v migrator_pw="$CASHFLOW_MIGRATOR_PASSWORD" \
  -v app_pw="$CASHFLOW_APP_PASSWORD" <<'SQL'
CREATE ROLE cashflow_migrator LOGIN PASSWORD :'migrator_pw';
CREATE ROLE cashflow_app LOGIN PASSWORD :'app_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
SQL

sh /usr/local/bin/cashflow-create-lookup-role.sh

for db in cashflow cashflow_test; do
  sh /usr/local/bin/cashflow-create-db.sh "$db"
done
echo "cashflow databases and roles created"
