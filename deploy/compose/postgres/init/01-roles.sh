#!/bin/sh
# Runs once, when the Postgres data volume is empty (docker-entrypoint-initdb.d).
# Creates the database and the two roles from docs/BLUEPRINT.md §4.1:
#   cashflow_migrator  owns every table; used only by Alembic
#   cashflow_app       the application; NO BYPASSRLS, so row-level security always applies
# (cashflow_debezium is added in phase 5.2, when Debezium arrives.)
set -eu

psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
  -v migrator_pw="$CASHFLOW_MIGRATOR_PASSWORD" \
  -v app_pw="$CASHFLOW_APP_PASSWORD" <<'SQL'
CREATE ROLE cashflow_migrator LOGIN PASSWORD :'migrator_pw';
CREATE ROLE cashflow_app LOGIN PASSWORD :'app_pw' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
CREATE DATABASE cashflow OWNER cashflow_migrator;
SQL

psql -v ON_ERROR_STOP=1 --username postgres --dbname cashflow <<'SQL'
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
echo "cashflow database and roles created"
