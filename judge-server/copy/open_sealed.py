# ruff: noqa: T201  (a check: it prints counts)
"""Can this server open every secret that was sealed on the big setup (Odoo, Gmail and
Salesforce logins, the platform's mail sender, staff phone codes)? Runs in a backend container
with the app's own settings, code and database role. Prints counts, never a value.

    python /copy/open_sealed.py      exit 1 if one secret can't be opened
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter

import asyncpg
from cashflow.config import load_settings
from cashflow.onboarding.platform_mailbox import platform_mail_context
from cashflow.platform.mfa import mfa_context
from cashflow.security.envelope import (
    DecryptionError,
    Sealed,
    context_for,
    kms_from_settings,
    open_sealed,
)

SEALED = "secret_ciphertext, wrapped_data_key, kms_key_id"


async def main() -> int:
    settings = load_settings()
    kms = kms_from_settings(settings)
    url = settings.database_url.get_secret_value().replace("postgresql+asyncpg://", "postgresql://")
    db = await asyncpg.connect(url)
    opened: Counter[str] = Counter()
    failed: Counter[str] = Counter()

    def try_open(what: str, row: asyncpg.Record, context: bytes) -> None:
        sealed = Sealed(
            bytes(row["secret_ciphertext"]), bytes(row["wrapped_data_key"]), row["kms_key_id"]
        )
        try:
            open_sealed(kms, sealed, context)
            opened[what] += 1
        except DecryptionError:
            failed[what] += 1

    unsealed = 0
    try:
        for tenant in await db.fetch("SELECT tenant_id FROM platform_list_tenants()"):
            tid = tenant["tenant_id"]
            async with db.transaction():
                await db.execute("SELECT set_config('app.tenant_id', $1, true)", str(tid))
                for row in await db.fetch(f"SELECT kind::text AS kind, {SEALED} FROM connections"):
                    if row["secret_ciphertext"] is None:
                        unsealed += 1  # a connection without a secret (e.g. a folder)
                    else:
                        try_open(f"{row['kind']} login", row, context_for(tid, row["kind"]))
        for row in await db.fetch(f"SELECT {SEALED} FROM platform_mailbox"):
            try_open("platform mail sender", row, platform_mail_context())
        for row in await db.fetch(f"SELECT platform_user_id, {SEALED} FROM platform_user_mfa"):
            try_open("staff phone code", row, mfa_context(row["platform_user_id"]))
    finally:
        await db.close()
    for what in sorted(opened | failed):
        print(f"{'PASS' if not failed[what] else 'FAIL'} {what}: {opened[what]} opened, {failed[what]} not")
    print(f"connections without a secret: {unsealed}")
    print(f"sealed secrets: {opened.total()} opened, {failed.total()} not")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
