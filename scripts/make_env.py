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


def main() -> None:
    if TARGET.exists():
        print(".env already exists; leaving it alone")
        return
    values = {
        "POSTGRES_PASSWORD": token(),
        "CASHFLOW_MIGRATOR_PASSWORD": token(),
        "CASHFLOW_APP_PASSWORD": token(),
        "S3_ACCESS_KEY": "cashflow-" + secrets.token_hex(4),
        "S3_SECRET_KEY": token(30),
        "LOCAL_MASTER_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
    }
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
