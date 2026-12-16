#!/bin/sh
# The in-cluster Odoo 19's set-up (deploy/helm/odoo, 6.6 amendment), the init container of the
# Odoo pod: the same steps as the laptop's `make odoo-init` (scripts/odoo_bootstrap.py), on
# the same PVC the server then uses, before the server starts. Each step is safe to run again
# (a restart re-checks in ~1 minute; the first run installs Invoicing + the UAE chart, ~5-10).
#   0. the server's config (with the master password) into a memory-only volume;
#   1. wait for RDS (verify-full against the RDS CA: libpq's PG* variables);
#   2. `base` if the database is empty;
#   3. the company + the admin's password (files/company.py);
#   4. `account` + `l10n_ae` if missing;
#   5. the integration user + the two API keys given by Secrets Manager (files/keys.py).
# Secrets come from the environment and go to no log.
set -eu
umask 077
CONF=/run/odoo/odoo.conf
{
  echo "[options]"
  echo "addons_path = /mnt/extra-addons"
  echo "data_dir = /var/lib/odoo"
  echo "db_name = ${ODOO_DATABASE}"
  echo "dbfilter = ^${ODOO_DATABASE}\$"
  echo "list_db = False"
  echo "proxy_mode = True"
  echo "db_sslmode = verify-full"
  echo "db_maxconn = ${ODOO_DB_MAXCONN}"
  echo "workers = 0"
  echo "max_cron_threads = ${ODOO_CRON_THREADS}"
  echo "without_demo = True"
  echo "http_port = 8069"
  echo "log_level = info"
  echo "admin_passwd = ${ODOO_MASTER_PASSWORD}"
} > "$CONF"
echo "1/5 config written; waiting for the database"

state() {
  # The modules' states, one "name=state" per line; "empty" when Odoo isn't installed yet.
  python3 - "$@" <<'PY'
import sys, time
import psycopg2

for attempt in range(60):
    try:
        conn = psycopg2.connect(dbname=sys.argv[1], connect_timeout=5)
        break
    except psycopg2.OperationalError as exc:
        if attempt == 59:
            sys.exit(f"the database did not answer in 300 s: {str(exc).splitlines()[0]}")
        time.sleep(5)
with conn, conn.cursor() as cur:
    cur.execute("SELECT to_regclass('ir_module_module') IS NOT NULL")
    if not cur.fetchone()[0]:
        print("empty")
    else:
        cur.execute("SELECT name, state FROM ir_module_module WHERE name = ANY(%s)", (sys.argv[2:],))
        for name, st in cur.fetchall():
            print(f"{name}={st}")
conn.close()
PY
}

ODOO="odoo -c $CONF -d ${ODOO_DATABASE} --no-http --stop-after-init"
if state "${ODOO_DATABASE}" base | grep -qx "base=installed"; then
  echo "2/5 base: installed"
else
  echo "2/5 base: installing"
  $ODOO -i base
fi
echo "3/5 company"
odoo shell -c "$CONF" -d "${ODOO_DATABASE}" --no-http < /setup/company.py | grep '^CASHFLOW_BOOTSTRAP:company='
missing=""
states=$(state "${ODOO_DATABASE}" account l10n_ae)
for m in account l10n_ae; do
  echo "$states" | grep -qx "$m=installed" || missing="${missing:+$missing,}$m"
done
if [ -n "$missing" ]; then
  echo "4/5 installing $missing (a few minutes the first time)"
  $ODOO -i "$missing"
else
  echo "4/5 account + l10n_ae: installed"
fi
echo "5/5 integration user + API keys"
ODOO_KEYS_MODE=preset odoo shell -c "$CONF" -d "${ODOO_DATABASE}" --no-http < /setup/keys.py \
  | grep '^CASHFLOW_BOOTSTRAP:' > /tmp/keys.out
grep -q '^CASHFLOW_BOOTSTRAP:keys=done$' /tmp/keys.out || { echo "the key step did not finish" >&2; exit 1; }
cat /tmp/keys.out
rm -f /tmp/keys.out
echo "Odoo ${ODOO_DATABASE} is set up"
