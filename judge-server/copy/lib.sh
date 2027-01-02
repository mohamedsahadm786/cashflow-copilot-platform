# shellcheck shell=bash
# Shared by the export (in a pod next to RDS), the backup and the restore (on the server): the
# SAME code counts and fingerprints the rows on every side, so equal files mean equal data.
# Needs bash and psql; the caller sets PGHOST / PGUSER / PGPASSWORD / PGDATABASE.

# A transaction kept open in the background: its snapshot is what every dump reads.
hold() {
  coproc HOLD { psql -qAtX -v ON_ERROR_STOP=1; }
  HOLDER="$HOLD_PID"
  echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();" >&"${HOLD[1]}"
  SNAPSHOT=""
  read -r -t 30 SNAPSHOT <&"${HOLD[0]}" || true
  [ -n "$SNAPSHOT" ] || { echo "STOP: no snapshot of $PGDATABASE" >&2; exit 1; }
}
release() {
  printf 'COMMIT;\n\\q\n' >&"${HOLD[1]}"
  wait "$HOLDER" || true
}

# Tables of `public` with row-level security on ($1 = t) or off ($1 = f), one per line.
tables() {
  psql -qAtX -v ON_ERROR_STOP=1 -c "SELECT c.relname FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
      AND NOT c.relispartition AND c.relrowsecurity = '$1'::boolean ORDER BY 1"
}

# One line per table: <scope>|<table>|<rows>|<checksum>. The checksum is an MD5 over the sorted
# MD5s of every row's full content, so order doesn't matter and one changed character in one
# row (a password hash, a name, a sealed key) changes it.
#   $1 scope (a tenant id, or "shared")   $2 t|f: which tables   $3 a snapshot id, or ""
fingerprint() {
  local scope="$1" rls="$2" snapshot="$3" query
  query=$(psql -qAtX -v ON_ERROR_STOP=1 -c "SELECT string_agg(format(
      'SELECT %L, %L, count(*), md5(coalesce(string_agg(md5(t::text), '''' ORDER BY md5(t::text)), '''')) FROM public.%I AS t',
      '$scope', c.relname, c.relname), ' UNION ALL ' ORDER BY c.relname)
    FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
      AND NOT c.relispartition AND c.relrowsecurity = '$rls'::boolean")
  [ -n "$query" ] || return 0
  {
    echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"
    [ -z "$snapshot" ] || echo "SET TRANSACTION SNAPSHOT '$snapshot';"
    # The superuser of this server steps down first, so row-level security applies here too.
    [ -z "${AS_ROLE:-}" ] || echo "SET LOCAL ROLE ${AS_ROLE};"
    echo "SET LOCAL TimeZone = 'UTC'; SET LOCAL DateStyle = 'ISO'; SET LOCAL extra_float_digits = 1;"
    [ "$scope" = shared ] || echo "SET LOCAL app.tenant_id = '$scope';"
    echo "$query;"
    echo "COMMIT;"
  } | psql -qAtX -v ON_ERROR_STOP=1 | LC_ALL=C sort
}

# The files under $1 (Odoo's filestore), one "<sha256>  <path>" line each, sorted.
hash_files() { (cd "$1" && find filestore -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum); }

rows() { awk -F'|' '{n += $3} END {print n + 0}' "$1"; }
