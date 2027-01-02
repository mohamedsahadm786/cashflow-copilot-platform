#!/bin/bash
# The data copy, step 2, inside this server's own Postgres container (manage.sh copies this
# folder and the dumps to /restore). REPLACES this server's databases. Stops at the first
# difference between the source's fingerprints and what arrived.
#
#   restore.sh <folder with the dumps> <rehearsal|live>
#   env: *_DB_PASSWORD (roles.sql), ODOO_DATABASES, NEW_ODOO_URL, [OLD_ODOO_URL]
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"
FROM="${1:?}"
MODE="${2:?}"
export PGUSER=postgres
run() { psql -qX -v ON_ERROR_STOP=1 "$@"; }

(cd "$FROM" && sha256sum --quiet -c SHA256SUMS) || { echo "STOP: a file was damaged on the way" >&2; exit 1; }
run -d postgres -f "$here/roles.sql"

fresh() {  # database, owner
  run -d postgres -c "DROP DATABASE IF EXISTS \"$1\" WITH (FORCE)" -c "CREATE DATABASE \"$1\" OWNER \"$2\""
  run -d "$1" -c "ALTER SCHEMA public OWNER TO \"$2\""
}
load() { pg_restore --exit-on-error --no-password -d "$1" "${@:2}"; }

same() {  # database
  local now="/tmp/$1.now"
  if ! diff -q "$FROM/$1.manifest" "$now" > /dev/null; then
    echo "STOP: $1 is NOT the same as the source (source '<', here '>'; table and number of rows):" >&2
    diff "$FROM/$1.manifest" "$now" | grep '^[<>]' | sed 's/^\([<>]\) [^|]*|\([^|]*\)|\([0-9]*\)|.*/\1 \2 \3 rows, other content or count/' | head -20 >&2 || true
    exit 1
  fi
  echo "$1: PASS, every table has the same content ($(wc -l < "$now") table checksums, $(rows "$now") rows)"
}

# ---------------------------------------------------------------- the app
fresh cashflow cashflow_migrator
if [ -f "$FROM/cashflow.dump" ]; then  # our own backup: one file, made by the superuser
  load cashflow "$FROM/cashflow.dump"
else
  load cashflow "$FROM/cashflow.schema.dump"
  load cashflow --disable-triggers "$FROM/cashflow.shared.dump"
  while read -r t; do
    load cashflow --disable-triggers "$FROM/cashflow.tenant.$t.dump" < /dev/null
  done < "$FROM/cashflow.tenants"
fi
run -d cashflow -c "ANALYZE"
export PGDATABASE=cashflow
{
  AS_ROLE=cashflow_migrator fingerprint shared f ""
  while read -r t; do
    AS_ROLE=cashflow_migrator fingerprint "$t" t "" < /dev/null
  done < "$FROM/cashflow.tenants"
} > /tmp/cashflow.now
same cashflow
# Nothing more than that arrived either: the superuser sees every row.
all=$(run -At -c "SELECT string_agg(format('SELECT count(*) AS n FROM public.%I', c.relname), ' UNION ALL ')
  FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p') AND NOT c.relispartition")
total=$(run -At -c "SELECT sum(n) FROM ($all) AS x")
want=$(rows "$FROM/cashflow.manifest")
[ "$total" = "$want" ] || { echo "STOP: $total rows here, $want in the source" >&2; exit 1; }

# The wall between companies is still standing.
run <<'SQL'
DO $$
DECLARE bad text; seen bigint; t uuid;
BEGIN
  SELECT string_agg(relname, ', ') INTO bad FROM pg_class
   WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p')
     AND relrowsecurity AND NOT relforcerowsecurity;
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'row-level security is not forced on: %', bad; END IF;
  IF (SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relrowsecurity) < 20 THEN
    RAISE EXCEPTION 'row-level security is missing';
  END IF;
  SELECT string_agg(rolname, ', ') INTO bad FROM pg_roles
   WHERE rolname IN ('cashflow_app', 'cashflow_migrator', 'cashflow_lookup', 'odoo', 'temporal')
     AND (rolsuper OR rolbypassrls);
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'roles with too much power: %', bad; END IF;
  SELECT id INTO t FROM tenants LIMIT 1;
  SET LOCAL ROLE cashflow_app;
  SELECT count(*) INTO seen FROM tenants;
  IF seen <> 0 THEN RAISE EXCEPTION 'the app sees % companies without naming one', seen; END IF;
  PERFORM set_config('app.tenant_id', t::text, true);
  SELECT count(*) INTO seen FROM tenants;
  IF seen <> 1 THEN RAISE EXCEPTION 'the app sees % companies instead of its own', seen; END IF;
END $$;
SQL
echo "row-level security: forced on every company table; the app sees one company at a time"

# ---------------------------------------------------------------- Odoo
for db in ${ODOO_DATABASES:?}; do
  fresh "$db" odoo
  load "$db" "$FROM/$db.dump"
  run -d "$db" -c "ANALYZE"
  PGDATABASE="$db" fingerprint shared f "" > "/tmp/$db.now"
  same "$db"
  # Links Odoo writes name its new address.
  run -d "$db" -v url="${NEW_ODOO_URL:?}" <<'SQL'
UPDATE ir_config_parameter SET value = :'url' WHERE key = 'web.base.url';
SQL
done

# ---------------------------------------------------------------- Temporal
if [ "$MODE" = live ]; then
  for db in temporal temporal_visibility; do
    fresh "$db" temporal
    load "$db" "$FROM/$db.dump"
    run -d "$db" -c "ANALYZE"
    PGDATABASE="$db" fingerprint shared f "" > "/tmp/$db.now"
    same "$db"
  done
  # The old machines' addresses; this server writes its own.
  run -d temporal -c "TRUNCATE cluster_membership"
else
  for db in temporal temporal_visibility; do fresh "$db" temporal; done
  echo "Temporal: empty (rehearsal; the schedules are made again)"
fi

# ---------------------------------------------------------------- this server's differences
run -d cashflow -v old="${OLD_ODOO_URL:-}" -v new="$NEW_ODOO_URL" <<'SQL'
-- A company that connected Odoo by its public address follows it to the new one.
UPDATE connections SET config = replace(config::text, rtrim(:'old', '/'), rtrim(:'new', '/'))::jsonb
 WHERE :'old' <> '' AND strpos(config::text, rtrim(:'old', '/')) > 0;
SQL
if [ "$MODE" = rehearsal ]; then
  # The big setup still reads and answers this mailbox: in the copy it stays off.
  run -d cashflow <<'SQL'
UPDATE connections SET status = 'disabled', last_error = NULL WHERE kind IN ('gmail', 'm365');
SQL
fi
left=$(run -d cashflow -At -c "SELECT count(*) FROM connections WHERE kind IN ('gmail', 'm365') AND status <> 'disabled'")
echo "mailboxes switched on in this copy: $left"
if [ "$MODE" = rehearsal ] && [ "$left" != 0 ]; then echo "STOP: a mailbox is on in a rehearsal" >&2; exit 1; fi
echo "databases restored ($MODE)"
