"""Create the private .env from .env.example, with random local secrets.

Only the laptop-only secrets are generated (database, S3 and the dev master key). API keys
for model providers stay empty: you paste your own when a phase needs them.
An existing .env is never overwritten (delete it first to start over; that also means
`make reset` for the Docker volumes, because Postgres keeps the old passwords).

Usage (from the repo root):  make env
"""

from __future__ import annotations

import base64
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE, TARGET = ROOT / ".env.example", ROOT / ".env"


def token(n: int = 24) -> str:
    return secrets.token_urlsafe(n)


def top_up(values: dict[str, str]) -> None:
    """An existing .env keeps every value. Keys added to .env.example later are appended,
    with a fresh secret when this script generates that one (e.g. ODOO_DB_PASSWORD)."""
    current = TARGET.read_text(encoding="utf-8")
    have = set(re.findall(r"^([A-Z0-9_]+)=", current, flags=re.MULTILINE))
    added = []
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if m and m.group(1) not in have:
            key = m.group(1)
            added.append(f"{key}={values.get(key, m.group(2))}")
    if not added:
        print(".env already exists and has every key; leaving it alone")
        return
    nl = chr(10)
    text = current.rstrip(nl) + nl + nl + "# added by make env" + nl + nl.join(added) + nl
    TARGET.write_text(text, encoding="utf-8", newline=nl)
    print(f".env kept; added {', '.join(a.split('=')[0] for a in added)}")


def main() -> None:
    values = {
        "POSTGRES_PASSWORD": token(),
        "CASHFLOW_MIGRATOR_PASSWORD": token(),
        "CASHFLOW_APP_PASSWORD": token(),
        "CASHFLOW_DEBEZIUM_PASSWORD": token(),  # 5.2: the events profile
        "CASHFLOW_TEMPORAL_PASSWORD": token(),  # 6.2a: Temporal on the k3d Postgres
        "CASHFLOW_KAFKA_ERP_WRITER_PASSWORD": token(),  # 6.2b: Strimzi SCRAM user
        "CASHFLOW_KAFKA_SIGNALLER_PASSWORD": token(),  # 6.2b: Strimzi SCRAM user
        "CASHFLOW_KAFKA_COLLECTIONS_PASSWORD": token(),  # 6.2b: Strimzi SCRAM user
        "CASHFLOW_KAFKA_CDC_PASSWORD": token(),  # 6.2b: Strimzi SCRAM user
        "CASHFLOW_KAFKA_OPS_PASSWORD": token(),  # 6.2b: Strimzi SCRAM user
        "S3_ACCESS_KEY": "cashflow-" + secrets.token_hex(4),
        "S3_SECRET_KEY": token(30),
        "LOCAL_MASTER_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "SSO_FLOW_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
        "ODOO_DB_PASSWORD": token(),
        "ODOO_ADMIN_PASSWORD": token(),
    }
    if TARGET.exists():
        top_up(values)
        return
    text = EXAMPLE.read_text(encoding="utf-8")
    for key, value in values.items():
        text, n = re.subn(rf"^{key}=.*$", f"{key}={value}", text, flags=re.MULTILINE)
        if n != 1:
            sys.exit(f".env.example must contain exactly one {key}= line")
    text = text.replace(
        "cashflow_app:CHANGE_ME@", f"cashflow_app:{values['CASHFLOW_APP_PASSWORD']}@"
    ).replace(
        "cashflow_migrator:CHANGE_ME@",
        f"cashflow_migrator:{values['CASHFLOW_MIGRATOR_PASSWORD']}@",
    )
    if "CHANGE_ME" in text:
        sys.exit("a CHANGE_ME placeholder was left in .env")
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print("wrote .env with fresh local secrets (it is git-ignored)")


if __name__ == "__main__":
    main()
