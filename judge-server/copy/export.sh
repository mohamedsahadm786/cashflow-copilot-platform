#!/bin/bash
# The data copy, step 1: READ ONLY. Runs in a short-lived pod inside the big setup's network
# (js.py makes and removes it), or in CI against a test database.
#
# The problem it solves: every customer table has FORCE ROW LEVEL SECURITY and RDS gives no
# role that may bypass it, so a normal pg_dump stops. So the app's database is read as its
# owner, company by company (`app.tenant_id` + --enable-row-security), all from ONE frozen
# snapshot. First it proves that no row can be missed: each such table must have a NOT NULL
# tenant_id that points at `tenants`, and every company is read.
#
#   env: PGHOST PGSSLMODE PGSSLROOTCERT  MIGRATOR_PASSWORD TEMPORAL_PASSWORD ODOO_PASSWORD
#        OUT (folder)  ODOO_DATABASES ("rimalcrest company2")  WITH_TEMPORAL (yes|no)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"
OUT="${OUT:?}"
umask 077
mkdir -p "$OUT"
export PGCONNECT_TIMEOUT=10

export_app() {
  export PGDATABASE=cashflow PGUSER=cashflow_migrator PGPASSWORD="$MIGRATOR_PASSWORD"
  local bad tenants t args=()
  bad=$(psql -qAtX -v ON_ERROR_STOP=1 -c "
    SELECT string_agg(c.relname, ', ') FROM pg_class c
     WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p') AND c.relrowsecurity
       AND c.relname <> 'tenants'
       AND NOT EXISTS (
         SELECT 1 FROM pg_attribute a JOIN pg_constraint k
                ON k.conrelid = c.oid AND k.contype = 'f' AND k.confrelid = 'public.tenants'::regclass
               AND a.attnum = ANY (k.conkey)
          WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND a.attnotnull)")
  if [ -n "$bad" ]; then
    echo "STOP: these tables could hide rows that belong to no company: $bad" >&2
    exit 1
  fi
  hold
  # The one lookup that lists every company (the owner may step into the lookup role).
  tenants=$(printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" \
    "SET TRANSACTION SNAPSHOT '$SNAPSHOT';" "SET LOCAL ROLE cashflow_lookup;" \
    "SELECT tenant_id FROM public.platform_list_tenants() ORDER BY 1;" "COMMIT;" \
    | psql -qAtX -v ON_ERROR_STOP=1)
  [ -n "$tenants" ] || { echo "STOP: no company found" >&2; exit 1; }
  echo "$tenants" > "$OUT/cashflow.tenants"

  pg_dump --schema-only -Fc --snapshot="$SNAPSHOT" -f "$OUT/cashflow.schema.dump"
  for t in $(tables t); do args+=("--exclude-table=public.$t"); done
  pg_dump --data-only -Fc --snapshot="$SNAPSHOT" "${args[@]}" -f "$OUT/cashflow.shared.dump"
  fingerprint shared f "$SNAPSHOT" > "$OUT/cashflow.manifest"
  args=()
  for t in $(tables t); do args+=("--table=public.$t"); done
  for t in $tenants; do
    PGOPTIONS="-c app.tenant_id=$t" pg_dump --data-only --enable-row-security -Fc \
      --snapshot="$SNAPSHOT" "${args[@]}" -f "$OUT/cashflow.tenant.$t.dump"
    fingerprint "$t" t "$SNAPSHOT" >> "$OUT/cashflow.manifest"
  done
  release
  echo "app database: $(wc -l < "$OUT/cashflow.tenants") companies, $(rows "$OUT/cashflow.manifest") rows"
}

# A database without row-level security, as its owner.
export_plain() {
  export PGDATABASE="$1" PGUSER="$2" PGPASSWORD="$3"
  hold
  pg_dump -Fc --snapshot="$SNAPSHOT" -f "$OUT/$1.dump"
  fingerprint shared f "$SNAPSHOT" > "$OUT/$1.manifest"
  release
  echo "$1: $(rows "$OUT/$1.manifest") rows"
}

export_app
for db in ${ODOO_DATABASES:?}; do export_plain "$db" odoo "$ODOO_PASSWORD"; done
if [ "${WITH_TEMPORAL:?}" = yes ]; then
  export_plain temporal temporal "$TEMPORAL_PASSWORD"
  export_plain temporal_visibility temporal "$TEMPORAL_PASSWORD"
fi
(cd "$OUT" && sha256sum -- *.dump *.manifest *.tenants > SHA256SUMS)
echo "export complete"
