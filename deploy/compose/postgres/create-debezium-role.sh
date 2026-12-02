#!/bin/sh
# Create or update cashflow_debezium (idempotent; phase 5.2, ADR-033, BLUEPRINT 4.1).
# Least privilege for Debezium's Postgres connector:
#   LOGIN + REPLICATION   to open a logical replication connection and create its slot
#   CONNECT on cashflow   the dev database (its slot and publication live there only)
#   SELECT on outbox      only the outbox; RLS still applies to any SELECT it makes (it
#                         has no tenant set, so it sees no rows). Logical decoding itself
#                         reads the WAL, not the table.
# No CREATE, no ownership, no superuser: the publication `cashflow_outbox` is created by
# migration 0026, and the connector runs with publication.autocreate.mode=disabled.
# The password comes from CASHFLOW_DEBEZIUM_PASSWORD (the repo-root .env, via Compose).
# Run by `make events-up` after the migrations:
#   docker exec cashflow-postgres-1 sh /usr/local/bin/cashflow-create-debezium-role.sh
set -eu
: "${CASHFLOW_DEBEZIUM_PASSWORD:?set CASHFLOW_DEBEZIUM_PASSWORD in .env (make env)}"

psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
  -v pw="$CASHFLOW_DEBEZIUM_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE cashflow_debezium LOGIN REPLICATION PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cashflow_debezium') \gexec
-- Existing role: make sure the attributes and the password match .env.
SELECT format('ALTER ROLE cashflow_debezium LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD %L', :'pw') \gexec
GRANT CONNECT ON DATABASE cashflow TO cashflow_debezium;
SQL

if ! psql -U postgres -d cashflow -tAc "SELECT to_regclass('public.outbox') IS NOT NULL" | grep -q t; then
  echo "the outbox table isn't there yet: run make db-upgrade, then this script again" >&2
  exit 1
fi
psql -v ON_ERROR_STOP=1 --username postgres --dbname cashflow <<'SQL'
GRANT USAGE ON SCHEMA public TO cashflow_debezium;
GRANT SELECT ON public.outbox TO cashflow_debezium;
SQL
psql -U postgres -d cashflow -tAc \
  "SELECT 'publication ' || pubname || ' publishes ' || CASE WHEN pubinsert AND NOT pubupdate AND NOT pubdelete THEN 'inserts only' ELSE 'MORE THAN INSERTS' END FROM pg_publication WHERE pubname = 'cashflow_outbox'" \
  | grep . || { echo "publication cashflow_outbox missing: run make db-upgrade" >&2; exit 1; }
echo "role cashflow_debezium ready"
