"""Retrieval eval (phase 3.4): hybrid search over the past disputes, against Postgres.

    cd backend && uv run python ../evals/retrieval/run_retrieval.py                 # replay
    cd backend && uv run --group embed python ../evals/retrieval/run_retrieval.py --mode record
    make eval                                                                       # the gate

**What it runs is what ships:** the 25 corpus disputes are loaded into a throwaway tenant
of the dev database (`cashflow.disputes.history`), indexed by `cashflow.search.index`
(vectors through the gateway, `tsv` from the same text), and every case is asked through
`cashflow.search.hybrid.search`: the real HNSW index, the real `websearch_to_tsquery`, the
real RRF. The tenant is deleted afterwards (also after a crash: the next run cleans it
first). So the suite needs Postgres (`docker compose ... up -d --wait postgres`, migrated);
the CI evals job starts one.

**The cases** (`retrieval_cases.py`): the corpus RAG set's items whose expected chunks are
disputes or emails (12, all `vector` mode, all English), and their 12 Arabic translations.

**What it reports**, for each of `vector`, `fts` and `hybrid` (the ablation: one code path,
one half switched off): recall@5, hit@5 and MRR over all cases, English and Arabic; the
cases' misses; whether the HNSW top 20 equals the exact cosine top 20 (`hnsw_equals_exact`).
**Targets** (approved 26 Nov 2026), in `targets`: hybrid recall@5 >= 0.90, MRR >= 0.75,
Arabic recall@5 >= 0.80, and hybrid at least equal on recall@5 and better on MRR than each
single method, or better on recall@5. Replays are deterministic, so the gate itself is
zero-tolerance (gates.toml).

**Record mode** embeds, with the local model, every text a replay needs that has no
recording yet: the 25 dispute documents, the queries, and all corpus emails as production
stores them (so the integration test's full-corpus sync replays its `embed_email` steps).
Nothing is sent anywhere: the model runs on this machine ($0).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import sys
import uuid
from decimal import Decimal
from typing import Any

from cashflow.config import REPO_ROOT, load_settings
from cashflow.connectors.mail.base import MessageRef
from cashflow.connectors.mail.fake import FakeMailbox, corpus_emails, provider_id
from cashflow.db.enums import EmbeddingSource, LlmMode
from cashflow.disputes.history import corpus_past_disputes, load_past_disputes
from cashflow.llm.catalog import load_catalog
from cashflow.llm.fixtures import VectorStore, embed_key
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.offline import FIXTURES, offline_gateway
from cashflow.llm.types import CallContext
from cashflow.llm.usage import UsageRecord
from cashflow.mail.parse import parse_email
from cashflow.search import hybrid
from cashflow.search.documents import email_document
from cashflow.search.index import dispute_sources, index_sources
from cashflow.tenancy.context import tenant_transaction
from retrieval_cases import Case, K, corpus_disputes, dispute_text, load_cases, score
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# A fixed throwaway tenant: a crashed run's rows are found and removed by the next one.
TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a15")
TENANT_SLUG = "eval-retrieval-3-4"
# name → (mode, full-text match rule). The shipped search is `hybrid` (any-word FTS);
# `fts_all` / `hybrid_all` are the first version (websearch_to_tsquery: every word), kept
# side by side: the one principled change the 3.4 eval allowed (BLUEPRINT "as built (3.4)").
VARIANTS: dict[str, tuple[hybrid.Mode, hybrid.FtsMatch]] = {
    "vector": ("vector", "any"),
    "fts": ("fts", "any"),
    "hybrid": ("hybrid", "any"),
    "fts_all": ("fts", "all"),
    "hybrid_all": ("hybrid", "all"),
}
MODES = tuple(VARIANTS)
TARGETS = {"recall_at_5": 0.90, "mrr": 0.75, "arabic_recall_at_5": 0.80}
DEPTH = hybrid.CANDIDATES  # MRR looks at the whole fused list, recall at its top 5
TABLES = ("embeddings", "disputes", "customers", "tenants")  # children first


async def record_missing(gateway: LlmGateway) -> dict[str, int]:
    """Embed (record mode) every text a replay needs that has no recording yet."""
    spec = load_catalog().embedding
    store = VectorStore(FIXTURES)
    box = FakeMailbox("ar@rimalcrest-distribution.example.com")
    emails = []
    for e in corpus_emails():
        parsed = parse_email((await box.fetch(MessageRef(provider_id(e)))).data)
        emails.append(email_document(parsed.subject, parsed.body_text))
    cases, _ = load_cases()
    wanted = {
        "document": [dispute_text(d) for d in corpus_disputes()] + emails,
        "query": [c.query for c in cases],
    }
    done: dict[str, int] = {}
    for kind, texts in wanted.items():
        missing = [
            t
            for t in dict.fromkeys(texts)
            if not store.path(
                embed_key(
                    model=spec.model,
                    revision=spec.revision,
                    max_seq_length=spec.max_seq_length,
                    kind=kind,
                    prompt=spec.prompts[kind],
                    text=t,
                )
            ).exists()
        ]
        for start in range(0, len(missing), 32):
            await gateway.embed(
                tenant_id=TENANT,
                texts=missing[start : start + 32],
                kind=kind,  # type: ignore[arg-type]
                ctx=CallContext(workflow_id="retrieval-eval-record"),
            )
        done[kind] = len(missing)
    return done


async def _drop(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with tenant_transaction(sessions, TENANT) as s:
        for table in TABLES:
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (fixed table names)


async def _load(sessions: async_sessionmaker[AsyncSession]) -> None:
    master = json.loads((REPO_ROOT / "corpus" / "master_data.json").read_text(encoding="utf-8"))
    async with tenant_transaction(sessions, TENANT) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": TENANT, "s": TENANT_SLUG},
        )
        for c in master["customers"]:
            await s.execute(
                text(
                    "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                    " payment_terms_days) VALUES (:t, :e, :n, :nn, :d)"
                ),
                {
                    "t": TENANT,
                    "e": str(c["erp_id"]),
                    "n": c["name"],
                    "nn": c["name"].lower(),
                    "d": c["payment_terms_days"],
                },
            )
        await load_past_disputes(s, TENANT, corpus_past_disputes())


def _exact_top(query: tuple[float, ...], docs: dict[str, tuple[float, ...]]) -> list[str]:
    scores = {r: math.fsum(a * b for a, b in zip(query, v, strict=True)) for r, v in docs.items()}
    return sorted(scores, key=lambda r: -scores[r])[:DEPTH]


async def evaluate(mode: LlmMode, calls: list[UsageRecord]) -> dict[str, Any]:
    if mode is not LlmMode.REPLAY:
        raise ValueError("the eval itself always replays; --mode record only records")
    gateway, usage = offline_gateway(LlmMode.REPLAY, {}, Decimal(0))
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    cases, scope = load_cases()
    try:
        await _drop(sessions)
        await _load(sessions)
        async with tenant_transaction(sessions, TENANT) as s:
            sources = await dispute_sources(s)
        await index_sources(sessions, gateway, TENANT, sources)
        ref_of = await _refs(sessions)
        ranked: dict[str, dict[str, list[str]]] = {m: {} for m in MODES}
        for case in cases:
            vector = await hybrid.embed_query(gateway, TENANT, case.query)
            async with tenant_transaction(sessions, TENANT) as s:
                for m, (how, match) in VARIANTS.items():
                    hits = await hybrid.hybrid_search(
                        s,
                        TENANT,
                        case.query,
                        vector,
                        (EmbeddingSource.DISPUTE,),
                        DEPTH,
                        mode=how,
                        fts_match=match,
                    )
                    ranked[m][case.id] = [ref_of[h.item.id] for h in hits]
        # A second gateway, so the check's own replays don't count as the suite's calls.
        checker, _ = offline_gateway(LlmMode.REPLAY, {}, Decimal(0))
        exact = await _exact_agreement(checker, sources, ref_of, cases, ranked["vector"])
    finally:
        await _drop(sessions)
        await engine.dispose()
    calls.extend(usage.rows)
    results = {m: score(ranked[m], cases) for m in MODES}
    return {
        "model": gateway.embedding_model,
        "scope": scope,
        "cases": len(cases),
        "documents": len(sources),
        "rrf_k": hybrid.RRF_K,
        "candidates_per_method": hybrid.CANDIDATES,
        "modes": results,
        "misses": {m: _misses(ranked[m], cases) for m in MODES},
        "hnsw_equals_exact": exact,
        "targets": _targets(results),
        "ranked": ranked,
    }


async def _refs(sessions: async_sessionmaker[AsyncSession]) -> dict[uuid.UUID, str]:
    async with tenant_transaction(sessions, TENANT) as s:
        return {r.id: r.ref for r in await s.execute(text("SELECT id, ref FROM disputes"))}


async def _exact_agreement(
    gateway: LlmGateway,
    sources: list[Any],
    ref_of: dict[uuid.UUID, str],
    cases: list[Case],
    by_hnsw: dict[str, list[str]],
) -> bool:
    """Is the index's top 20 the exact cosine top 20 (same vectors, computed here)?"""
    docs = await gateway.embed(
        tenant_id=TENANT, texts=[x.text for x in sources], kind="document", ctx=CallContext()
    )
    vectors = {ref_of[x.id]: v for x, v in zip(sources, docs.vectors, strict=True)}
    for case in cases:
        q = (await hybrid.embed_query(gateway, TENANT, case.query)).values
        if _exact_top(q, vectors) != by_hnsw[case.id]:
            return False
    return True


def _misses(ranked: dict[str, list[str]], cases: list[Case]) -> dict[str, list[str]]:
    return {
        c.id: sorted(c.expected - set(ranked[c.id][:K]))
        for c in cases
        if c.expected - set(ranked[c.id][:K])
    }


def _targets(results: dict[str, Any]) -> dict[str, Any]:
    h = results["hybrid"]["all"]
    singles = {m: results[m]["all"] for m in ("vector", "fts")}
    beats = {
        m: h["recall_at_5"] > s["recall_at_5"]
        or (h["recall_at_5"] == s["recall_at_5"] and h["mrr"] > s["mrr"])
        for m, s in singles.items()
    }
    return {
        "recall_at_5": {"target": TARGETS["recall_at_5"], "met": h["recall_at_5"] >= 0.90},
        "mrr": {"target": TARGETS["mrr"], "met": h["mrr"] >= 0.75},
        "arabic_recall_at_5": {
            "target": TARGETS["arabic_recall_at_5"],
            "met": results["hybrid"]["arabic"]["recall_at_5"] >= 0.80,
        },
        "hybrid_beats": beats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.mode == "record":
        from cashflow.llm.providers.local_embed import LocalEmbedder

        gateway, _ = offline_gateway(LlmMode.RECORD, {}, Decimal(0), embedder=LocalEmbedder())
        print("recorded:", asyncio.run(record_missing(gateway)))
        return 0
    calls: list[UsageRecord] = []
    r = asyncio.run(evaluate(LlmMode.REPLAY, calls))
    print(json.dumps({k: v for k, v in r.items() if k != "ranked"}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
