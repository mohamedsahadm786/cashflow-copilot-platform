"""Index everything one tenant has (operator tool, phase 3.4).

    make embed-backfill TENANT=rimalcrest     (= uv run python -m cashflow.search.backfill ...)

Embeds the tenant's past disputes and its searchable emails (the work classes) that have no
vector yet, or whose text changed, and writes `disputes.tsv`; safe to run again (what is
already right is left alone, `cashflow.search.index`). New emails don't need it: the
`embed_email` step of `EmailIngest` indexes each one after its facts are read.

`LLM_MODE` decides where the vectors come from, as for every model call: `replay` (the
default on the laptop and in tests) uses the recorded vectors of the corpus texts; `live`
or `record` loads the local model (`uv sync --group embed`, ~2.7 GB of RAM: stop other
heavy processes first).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cashflow.config import load_settings
from cashflow.db.enums import LlmMode
from cashflow.llm.gateway import build_gateway
from cashflow.llm.providers.local_embed import LocalEmbedder
from cashflow.search.index import index_tenant
from cashflow.tenancy.lookups import list_active_tenants


async def backfill(slug: str) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    embedder = None if settings.llm_mode is LlmMode.REPLAY else LocalEmbedder()
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}")
            return 1
        gateway = build_gateway(settings, sessions, redis, providers={}, embedder=embedder)
        summary = await index_tenant(sessions, gateway, tenant.tenant_id)
        for what, s in summary.items():
            print(f"{what}: embedded {s.embedded}, reused {s.reused}, unchanged {s.unchanged}")
        print(f"model {gateway.embedding_model} ({settings.llm_mode.value})")
        return 0
    finally:
        if embedder is not None:
            await embedder.aclose()
        await redis.aclose()
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", required=True, help="the tenant's slug, e.g. rimalcrest")
    return asyncio.run(backfill(parser.parse_args().tenant))


if __name__ == "__main__":
    sys.exit(main())
