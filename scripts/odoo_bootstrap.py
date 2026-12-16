"""Create the demo Odoo 19 (erp profile): database, company, chart of accounts, keys.

Steps (each one is safe to run again):
1. start Odoo's own Postgres and create the `rimalcrest` database (base module only);
2. set the company: Rimalcrest Distribution LLC, UAE, AED, its TRN;
3. install Invoicing (`account`) and the UAE localisation (`l10n_ae`, the UAE chart);
4. create the integration user (Invoicing rights only, not admin) and two API keys:
   ODOO_API_KEY for the connector, ODOO_ADMIN_API_KEY for the seeding script;
5. write the keys into .env (only if those lines are still empty) and start Odoo.

Usage (repo root):  make odoo-init        then  make odoo-seed

Steps 2 and 4 run Odoo-side code inside `odoo shell`: the files deploy/helm/odoo/files/
company.py and keys.py, the SAME files the in-cluster Odoo on EKS runs in its set-up container
(6.6). Their inputs travel as environment variables (`docker compose run -e NAME`, values from
this process's environment: never on a command line).
"""

from __future__ import annotations

import json
import os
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
# The Odoo-side steps, shared with the in-cluster Odoo (deploy/helm/odoo).
SNIPPETS = ROOT / "deploy" / "helm" / "odoo" / "files"


def compose(*args: str, stdin: str | None = None, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], input=stdin, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, **(env or {})},
    )
    if result.returncode != 0:
        sys.exit(f"docker compose {' '.join(args[:3])} failed:\n{result.stderr[-3000:]}")
    return result.stdout


def odoo(*args: str) -> None:
    compose("run", "--rm", "odoo", "odoo", "-d", DB, *args, "--stop-after-init")


def shell(snippet: str, env: dict[str, str]) -> str:
    """Run deploy/helm/odoo/files/<snippet> in `odoo shell`; `env` reaches it by name only."""
    names = [a for name in env for a in ("-e", name)]
    code = (SNIPPETS / snippet).read_text(encoding="utf-8")
    return compose(
        "run", "--rm", "-T", *names, "odoo", "odoo", "shell", "-d", DB, "--no-http",
        stdin=code, env=env,
    )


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
    company_env = {
        "TENANT_NAME": tenant["name"],
        "TENANT_TRN": tenant["trn"],
        "ODOO_ADMIN_PASSWORD": env_value("ODOO_ADMIN_PASSWORD"),
    }
    print("   ", marked(shell("company.py", company_env)))
    print("3/5 Invoicing + UAE localisation (a few minutes the first time) ...", flush=True)
    odoo("-i", "account,l10n_ae")
    print("4/5 integration user + API keys ...", flush=True)
    connector_key, admin_key = KEY_NAMES
    want_connector, want_admin = not env_value(connector_key), not env_value(admin_key)
    keys_env = {
        "ODOO_KEYS_MODE": "print",
        "WANT_CONNECTOR": "1" if want_connector else "0",
        "WANT_ADMIN": "1" if want_admin else "0",
    }
    out = marked(shell("keys.py", keys_env))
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
