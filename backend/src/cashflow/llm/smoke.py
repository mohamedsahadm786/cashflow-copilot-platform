"""The 2.1b proof: real model calls through the whole gateway, on the laptop stack.

    make llm-smoke            (Postgres + Redis up, `make demo` done, ANTHROPIC_API_KEY set)

Two calls for the demo tenant, same prompt (`bank_reference` v1), different bank lines:
1. `record` mode: calls the provider and saves the answer as a fixture under
   backend/tests/fixtures/llm/, which CI then replays with no key and no network;
2. `live` mode: the same system prompt again, so the provider can serve it from its cache.
   The proof is `cache_read_tokens > 0` on this call.

Both calls go through budgets, `llm_usage` rows and validation exactly like production.
This costs real money (a fraction of a cent on Haiku): it is run by hand, never in CI.
`--provider openai` runs the same against OpenAI (needs credit on that account).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.config import load_settings
from cashflow.db.enums import LlmMode, LlmTask, ResidencyTier
from cashflow.llm.catalog import load_catalog
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.schemas import BankReferenceFacts
from cashflow.llm.types import CallContext, PromptRef
from cashflow.tenancy.lookups import list_active_tenants

PROMPT = PromptRef("bank_reference", 1)
PATTERN = r"INV-\d{4}-\d{4}"
# Two corpus-style references (synthetic data only).
LINES = (
    "BULK PYMT AL NOOR MEDICAL SUPPLIES INV-2026-0081 INV-2026-0082",
    "TT TRF OASIS BLDG MAT 2026 0090 LESS CHG",
)


async def run(tenant_slug: str, provider: str) -> int:
    settings = load_settings()
    providers = providers_from_settings(settings)
    if provider not in providers:
        print(f"no API key for '{provider}' in .env", file=sys.stderr)
        return 2
    # Only the chosen provider, so a smoke run never silently uses another one.
    chosen = {provider: providers[provider]}
    catalog = load_catalog()
    if provider not in catalog.providers_for(ResidencyTier.GLOBAL):
        print(f"'{provider}' is not in the global tier", file=sys.stderr)
        return 2

    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    try:
        tenants = {t.slug: t.tenant_id for t in await list_active_tenants(sessions)}
        if tenant_slug not in tenants:
            print(f"tenant '{tenant_slug}' not found: run `make demo` first", file=sys.stderr)
            return 2
        tenant_id = tenants[tenant_slug]
        for mode, line in zip((LlmMode.RECORD, LlmMode.LIVE), LINES, strict=True):
            gateway = build_gateway(
                settings.model_copy(update={"llm_mode": mode}), sessions, redis, chosen
            )
            result = await gateway.complete(
                task=LlmTask.EXTRACT,
                tenant_id=tenant_id,
                prompt=PROMPT,
                variables={"pattern": PATTERN, "reference": line},
                schema=BankReferenceFacts,
                ctx=CallContext(workflow_id="llm-smoke", quarantined=True),
            )
            u = result.usage
            print(
                f"{mode.value:6} {result.provider}/{result.model} {result.status.value}: "
                f"in {u.input_tokens}, out {u.output_tokens}, cache read {u.cache_read_tokens}, "
                f"cache write {u.cache_write_tokens}, ${result.cost_usd}\n"
                f"       {line!r} -> {result.value.model_dump()}"
            )
    finally:
        for p in providers.values():
            await p.aclose()
        await redis.aclose()
        await engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", default="rimalcrest")
    parser.add_argument("--provider", default="anthropic", choices=["anthropic", "openai"])
    args = parser.parse_args()
    return asyncio.run(run(args.tenant, args.provider))


if __name__ == "__main__":
    sys.exit(main())
