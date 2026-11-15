"""Create the demo Odoo 19 (erp profile): database, company, chart of accounts, keys.

Steps (each one is safe to run again):
1. start Odoo's own Postgres and create the `rimalcrest` database (base module only);
2. set the company: Rimalcrest Distribution LLC, UAE, AED, its TRN;
3. install Invoicing (`account`) and the UAE localisation (`l10n_ae`, the UAE chart);
4. create the integration user (Invoicing rights only, not admin) and two API keys:
   ODOO_API_KEY for the connector, ODOO_ADMIN_API_KEY for the seeding script;
5. write the keys into .env (only if those lines are still empty) and start Odoo.

Usage (repo root):  make odoo-init        then  make odoo-seed
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
MASTER = ROOT / "corpus" / "master_data.json"
COMPOSE = [
    "docker", "compose", "--env-file", str(ENV),
    "-f", str(ROOT / "deploy" / "compose" / "docker-compose.yml"), "--profile", "erp",
]
# `--test` builds rimalcrest_test instead, with its own keys: the connector's contract tests
# write to it (payments), so the demo database never drifts from the corpus.
TEST = "--test" in sys.argv
DB = "rimalcrest_test" if TEST else "rimalcrest"
KEY_NAMES = (
    ("ODOO_TEST_API_KEY", "ODOO_TEST_ADMIN_API_KEY") if TEST
    else ("ODOO_API_KEY", "ODOO_ADMIN_API_KEY")
)
MARK = "CASHFLOW_BOOTSTRAP:"


def compose(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], input=stdin, capture_output=True, text=True, encoding="utf-8"
    )
    if result.returncode != 0:
        sys.exit(f"docker compose {' '.join(args[:3])} failed:\n{result.stderr[-3000:]}")
    return result.stdout


def odoo(*args: str) -> None:
    compose("run", "--rm", "odoo", "odoo", "-d", DB, *args, "--stop-after-init")


def shell(code: str) -> str:
    return compose("run", "--rm", "-T", "odoo", "odoo", "shell", "-d", DB, "--no-http", stdin=code)


COMPANY = """
tenant = {tenant}
company = env.company
aed = env.ref("base.AED")
aed.active = True
company.write({{
    "name": tenant["name"],
    "country_id": env.ref("base.ae").id,
    "currency_id": aed.id,
    "vat": tenant["trn"],
}})
env.ref("base.user_admin").password = {admin_password}  # never the default admin/admin
env.cr.commit()
print("{mark}company=" + company.name)
"""

KEYS = """
import datetime
users = env["res.users"]
user = users.search([("login", "=", "cashflow-integration")])
group = env.ref("account.group_account_invoice")  # Invoicing: Billing (no settings, no admin)
groups_field = "group_ids" if "group_ids" in users._fields else "groups_id"
if not user:
    user = users.create({{
        "name": "Cashflow Copilot integration",
        "login": "cashflow-integration",
        groups_field: [(6, 0, [env.ref("base.group_user").id, group.id])],
    }})
keys = env["res.users.apikeys"]
want_connector, want_admin = {want_connector}, {want_admin}
# Odoo caps non-admin keys at 90 days: rotate with `make odoo-init` after emptying the lines.
expires = datetime.datetime.now() + datetime.timedelta(days=89)
if want_connector:
    k = keys.with_user(user)._generate(None, "cashflow-connector", expires)
    print("{mark}ODOO_API_KEY=" + k)
if want_admin:
    k = keys.with_user(env.ref("base.user_admin"))._generate(None, "cashflow-seed", expires)
    print("{mark}ODOO_ADMIN_API_KEY=" + k)
print("{mark}chart=" + (env.company.chart_template or "none"))
env.cr.commit()
"""


def env_value(key: str) -> str:
    m = re.search(rf"^{key}=(.*)$", ENV.read_text(encoding="utf-8"), flags=re.MULTILINE)
    return m.group(1).strip() if m else ""


def set_env(key: str, value: str) -> None:
    text = ENV.read_text(encoding="utf-8")
    text, n = re.subn(rf"^{key}=.*$", f"{key}={value}", text, flags=re.MULTILINE)
    if n != 1:
        sys.exit(f".env must contain exactly one {key}= line (run make env)")
    ENV.write_text(text, encoding="utf-8", newline=chr(10))


def marked(output: str) -> dict[str, str]:
    found = {}
    for line in output.splitlines():
        if line.startswith(MARK):
            key, _, value = line[len(MARK):].partition("=")
            found[key] = value
    return found


def main() -> None:
    for key in ("ODOO_DB_PASSWORD", "ODOO_ADMIN_PASSWORD"):
        if not env_value(key):
            sys.exit(f"{key} is empty in .env: run `make env` first")
    tenant = json.loads(MASTER.read_text(encoding="utf-8"))["tenant"]

    print("1/5 Odoo's Postgres + database (base) ...", flush=True)
    compose("up", "-d", "--wait", "odoo-db")
    odoo("-i", "base")
    print("2/5 company ...", flush=True)
    company = COMPANY.format(
        tenant=repr(tenant), admin_password=repr(env_value("ODOO_ADMIN_PASSWORD")), mark=MARK
    )
    print("   ", marked(shell(company)))
    print("3/5 Invoicing + UAE localisation (a few minutes the first time) ...", flush=True)
    odoo("-i", "account,l10n_ae")
    print("4/5 integration user + API keys ...", flush=True)
    connector_key, admin_key = KEY_NAMES
    want_connector, want_admin = not env_value(connector_key), not env_value(admin_key)
    out = marked(shell(KEYS.format(want_connector=want_connector, want_admin=want_admin, mark=MARK)))
    for generic, key in (("ODOO_API_KEY", connector_key), ("ODOO_ADMIN_API_KEY", admin_key)):
        if generic in out:
            set_env(key, out[generic])
            print(f"    {key} written to .env")
    print(f"    chart of accounts: {out.get('chart')}")
    print("5/5 starting Odoo ...", flush=True)
    compose("up", "-d", "--wait", "odoo")
    # Two databases share one Odoo and the database manager page is off, so the login link
    # must name the database (the browser remembers it after the first login).
    print(f"Odoo is ready: http://localhost:8069/web/login?db={DB}")
    print("  user admin, password = ODOO_ADMIN_PASSWORD in .env")


if __name__ == "__main__":
    main()
