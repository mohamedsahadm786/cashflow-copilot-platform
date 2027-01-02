#!/bin/bash
# This server's own backup, inside its Postgres container. Here a superuser exists, so each
# database is one plain dump; the fingerprints are made as in the export, so restoring a
# backup is checked just as strictly.     backup.sh <folder>      env: ODOO_DATABASES
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"
OUT="${1:?}"
umask 077
mkdir -p "$OUT"
export PGUSER=postgres

for db in cashflow ${ODOO_DATABASES:?} temporal temporal_visibility; do
  export PGDATABASE="$db"
  hold
  pg_dump -Fc --snapshot="$SNAPSHOT" -f "$OUT/$db.dump"
  if [ "$db" = cashflow ]; then
    printf '%s\n' "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" "SET TRANSACTION SNAPSHOT '$SNAPSHOT';" \
      "SELECT id FROM tenants ORDER BY 1;" "COMMIT;" | psql -qAtX -v ON_ERROR_STOP=1 > "$OUT/cashflow.tenants"
    AS_ROLE=cashflow_migrator fingerprint shared f "$SNAPSHOT" > "$OUT/$db.manifest"
    while read -r t; do
      AS_ROLE=cashflow_migrator fingerprint "$t" t "$SNAPSHOT" < /dev/null
    done < "$OUT/cashflow.tenants" >> "$OUT/$db.manifest"
  else
    fingerprint shared f "$SNAPSHOT" > "$OUT/$db.manifest"
  fi
  release
done
(cd "$OUT" && sha256sum -- *.dump *.manifest *.tenants > SHA256SUMS)
echo "backup made"
