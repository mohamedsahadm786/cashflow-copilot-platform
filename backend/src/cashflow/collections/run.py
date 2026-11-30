"""Run the collections once for one tenant, without Temporal (phase 4.1; demos and checks).

    make collections-scan TENANT=rimalcrest [TODAY=2026-11-15]

The same steps the workflows run, in one process: `open_cases` (the daily scan), then per
case `evaluate` → `draft_step` / `send_step` until the case has to wait (a person's
decision, a date, a pause) or has ended. Run it again after a person approved a reminder in
the browser: the approved one is sent then (the guarded send: the allowlist and the caps
again; the fake mailbox writes an `.eml` under `var/sent_mail/`). The model follows
`LLM_MODE` (replay by default: a missing recording is an error, never a silent template).
`NO_MODEL=1` (`--no-model`) drafts every reminder from the reviewed template, recorded as
`fallback_reason = model_error:unavailable` (honest: no model was asked), for a demo with
no AI credit.

`TODAY` (a UAE date, ISO) replaces "today" for the walkthrough: the corpus's invoices have
fixed due dates (Al Noor INV-2026-0076 is due 16 Oct 2026: the final notice is due from
15 Nov, the call from 30 Nov). Without it, `uae_today()`.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys
import uuid
from typing import Any, cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.collections import case
from cashflow.config import AppEnv, load_settings
from cashflow.connectors.mail.gmail import gmail_app_from_settings
from cashflow.crm.holds import uae_today
from cashflow.db.enums import LlmMode
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.types import ProviderUnavailable
from cashflow.security.envelope import kms_from_settings
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.credit_activities import mailbox_opener

MAX_TURNS = 6  # per case and run: draft → wait, or send → next date


class NoModel:
    """`--no-model`: every draft call answers "no provider", so the template is used."""

    async def complete(self, **_: Any) -> Any:
        raise ProviderUnavailable("--no-model: no model was asked")


async def run(slug: str, today: dt.date, no_model: bool = False) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    providers: dict[str, Any] = (
        dict(providers_from_settings(settings)) if settings.llm_mode is not LlmMode.REPLAY else {}
    )
    try:
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}")
            return 1
        gateway = (
            cast(LlmGateway, NoModel())
            if no_model
            else build_gateway(settings, sessions, redis, providers)
        )
        opener = mailbox_opener(
            allow_fake=settings.app_env is not AppEnv.PROD,
            kms=kms_from_settings(settings),
            gmail=gmail_app_from_settings(settings),
        )
        tid = tenant.tenant_id
        invoices = await case.open_cases(sessions, tid, today)
        print(f"{slug}: {len(invoices)} open collection cases on {today.isoformat()}")
        for invoice in invoices:
            iid = uuid.UUID(invoice)
            for _ in range(MAX_TURNS):
                d = await case.evaluate(sessions, tid, iid, today)
                if d.kind == "draft" and d.step is not None:
                    done = await case.draft_step(sessions, gateway, tid, iid, d.step, today)
                    print(
                        f"  {invoice}: step {d.step} {done.outcome} ({done.source},"
                        f" {done.fallback_reason or 'checks passed'})"
                    )
                    continue
                if d.kind == "send" and d.message_id is not None:
                    sent = await case.send_step(
                        sessions, tid, iid, uuid.UUID(d.message_id), opener, today
                    )
                    print(f"  {invoice}: sent? {sent.outcome} {sent.reason or ''}")
                    if sent.outcome in ("sent", "blocked", "failed", "withdrawn"):
                        continue
                break
            print(f"  {invoice}: {d.kind} {d.reason or ''} {d.wait_days or ''}".rstrip())
        return 0
    finally:
        for p in providers.values():
            await p.aclose()
        await redis.aclose()
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", default="rimalcrest")
    parser.add_argument("--today", help="a UAE date, YYYY-MM-DD (default: today)")
    parser.add_argument("--no-model", action="store_true", help="templates only (no AI)")
    args = parser.parse_args()
    today = dt.date.fromisoformat(args.today) if args.today else uae_today()
    return asyncio.run(run(args.tenant, today, args.no_model))


if __name__ == "__main__":
    sys.exit(main())
