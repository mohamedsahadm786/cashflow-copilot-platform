"""Index a tenant's contracts and policies (operator tool, phase 3.5).

    make index-documents TENANT=rimalcrest
    (= cd backend && uv run python -m cashflow.documents.index_documents --tenant rimalcrest)

Reads every PDF under `corpus/msas/` (MSAs: the customer is the Buyer on the cover page) and
`corpus/policies/` (or `--root DIR` with the same two folders), stores each in object storage
and builds its section tree with summaries (`cashflow.documents.index`). Safe to run again:
an unchanged file is left alone, and an unchanged section is never summarized twice.

`LLM_MODE` decides where the summaries come from, as for every model call: `replay` (the
default on the laptop and in tests) uses the recorded answers; `live` or `record` calls
Haiku through the gateway (a few cents for the 13 corpus PDFs; the tenant's daily budget
applies). Needs Postgres, Redis and object storage up (`make up-lite`).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.config import load_settings
from cashflow.documents.corpus import CORPUS, index_corpus_documents
from cashflow.documents.summaries import PROMPT
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.storage.objects import object_store_from_settings
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants


async def index_documents(slug: str, root: Path) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    providers = providers_from_settings(settings)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}")
            return 1
        gateway = build_gateway(settings, sessions, redis, providers)
        store = object_store_from_settings(settings)
        await store.ensure_bucket()
        results = await index_corpus_documents(sessions, gateway, store, tenant.tenant_id, root)
        for item, r in results:
            what = (
                "unchanged"
                if r.unchanged
                else f"{r.summarized} summarized ({r.extractive} extractive), {r.cached} cached"
            )
            fallback = " (no numbering: one node per page)" if r.fallback else ""
            print(f"{item.path.name}: {r.nodes} nodes, depth {r.max_depth}, {what}{fallback}")
        async with tenant_transaction(sessions, tenant.tenant_id) as s:
            cost = (
                await s.execute(
                    text(
                        "SELECT coalesce(sum(cost_usd), 0) FROM llm_usage"
                        " WHERE prompt_name = :name AND prompt_version = :version"
                    ),
                    {"name": PROMPT.name, "version": PROMPT.version},
                )
            ).scalar_one()
        print(f"{PROMPT} spend so far for this tenant: ${cost} ({settings.llm_mode.value})")
        return 0
    finally:
        for p in providers.values():
            await p.aclose()
        await redis.aclose()
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", required=True, help="the tenant's slug, e.g. rimalcrest")
    parser.add_argument("--root", type=Path, default=CORPUS, help="holds msas/ and policies/")
    args = parser.parse_args()
    return asyncio.run(index_documents(args.tenant, args.root))


if __name__ == "__main__":
    sys.exit(main())
