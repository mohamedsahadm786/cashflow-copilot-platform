"""PageIndex eval (phase 3.5): `find_clause` over the demo seller's contracts and policies,
against Postgres, beside hybrid search over the same sections as chunks.

    cd backend && uv run python ../evals/pageindex/run_pageindex.py                  # replay
    cd backend && uv run python ../evals/pageindex/run_pageindex.py --mode record    # Haiku
    cd backend && uv run --group embed python ../evals/pageindex/run_pageindex.py
        --mode record-vectors                         # bge-m3, local (one command line)
    make eval                                                                        # the gate

**What it runs is what ships:** the 10 MSAs and 3 policies are indexed into a throwaway tenant
of the dev database by `cashflow.documents.corpus` (the customer of each MSA read from its
cover page; the PDFs in a memory object store), the summaries through the gateway; then each
case goes through `cashflow.documents.lookup.find_clause` for the case's customer. The tenant
is deleted afterwards (and first, after a crash). So the suite needs Postgres, migrated.

**The cases** (`pageindex_cases.py`): the 12 corpus `pageindex` items + 12 Arabic
translations (synthetic). **Reports:** top-1 / top-3 (exact section) and within-top-3, overall,
English, Arabic; the lookups' cost (the gate's `llm` block: lookups only) and model calls;
picks dropped by the code check; the indexing (per document: sections, depth, fallback; its
summary calls and their live cost); **the named proof** `techmart_damage_window` (rag-p-001
→ `msa_01_techmart.pdf` §7.3, first, its text holding the 7 Business Days); and **the
comparison**: the same questions through 3.4's hybrid search (`cashflow.search.hybrid`:
HNSW + full text + RRF) over every section's text as a chunk, restricted to the same
candidate documents (vector-only, FTS-only and hybrid), and hybrid over all 13 documents
(one index for everything, as plain chunk retrieval would do).

**Targets (approved 26 Nov 2026)**, in `targets`: top-3 >= 11/12, top-1 >= 9/12 (English
corpus items), Arabic top-3 >= 10/12, TechMart → §7.3. Replays are deterministic, so the
gate is zero-tolerance (gates.toml).

**Record modes:** `record` makes the real Haiku calls (summaries, then lookups; whatever is
already recorded is replayed, `keep_recorded`), capped at `BUDGET_USD`; `record-vectors`
embeds, with the local model, every section chunk and query a replay needs (no database,
$0). Record the vectors first: the replay of the comparison needs them.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import uuid
from decimal import Decimal
from typing import Any

from cashflow.config import load_settings
from cashflow.db.enums import EmbeddingSource, LlmMode
from cashflow.documents import lookup
from cashflow.documents.corpus import buyer_name, corpus_documents, index_corpus_documents
from cashflow.documents.parse import parse_pdf
from cashflow.evals.report import live_cost, percentile
from cashflow.llm.catalog import load_catalog
from cashflow.llm.fixtures import VectorStore, embed_key
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.offline import FIXTURES, MemoryUsage, offline_gateway
from cashflow.llm.providers import Provider
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.types import CallContext
from cashflow.llm.usage import UsageRecord
from cashflow.search import hybrid
from cashflow.search.documents import node_document
from cashflow.search.index import index_sources, node_sources
from cashflow.storage.objects import MemoryObjectStore
from cashflow.tenancy.context import tenant_transaction
from pageindex_cases import TOP, Case, load_cases, master_customers, score
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a35")
TENANT_SLUG = "eval-pageindex-3-5"
BUDGET_USD = Decimal("1")  # the agreed cap for the 3.5 recordings (26 Nov 2026)
TARGETS = {"top3": 11, "top1": 9, "arabic_top3": 10}
PROOF_CASE = "rag-p-001"
PROOF_WORDS = "7 Business Days"
TABLES = ("embeddings", "document_nodes", "documents", "customers", "tenants")  # children first
Ranked = dict[str, list[tuple[str, str]]]


async def _drop(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with tenant_transaction(sessions, TENANT) as s:
        for table in TABLES:
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (fixed table names)


async def _load(sessions: async_sessionmaker[AsyncSession]) -> dict[str, uuid.UUID]:
    """The tenant and its 10 customers (master data); customer name → id."""
    ids: dict[str, uuid.UUID] = {}
    async with tenant_transaction(sessions, TENANT) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": TENANT, "s": TENANT_SLUG},
        )
        for c in master_customers():
            ids[c["name"]] = (
                await s.execute(
                    text(
                        "INSERT INTO customers (tenant_id, erp_id, name, name_normalised,"
                        " payment_terms_days, aliases) VALUES (:t, :e, :n, :nn, :d, :a)"
                        " RETURNING id"
                    ),
                    {
                        "t": TENANT,
                        "e": str(c["erp_id"]),
                        "n": c["name"],
                        "nn": c["name"].lower(),
                        "d": c["payment_terms_days"],
                        "a": c["aliases"],
                    },
                )
            ).scalar_one()
    return ids


def _check_cases(cases: list[Case]) -> None:
    """An MSA case's customer (named in its question) must be that MSA's Buyer."""
    buyers = {
        d.path.name: buyer_name(d.path.read_bytes())
        for d in corpus_documents()
        if d.kind.value == "msa"
    }
    for c in cases:
        if c.expected.file in buyers and c.customer_named and buyers[c.expected.file] != c.customer:
            raise ValueError(f"{c.id}: names {c.customer}, expects {c.expected.file}")


def _llm_gateways(
    mode: LlmMode, providers: dict[str, Provider]
) -> tuple[LlmGateway, MemoryUsage, LlmGateway, MemoryUsage]:
    """One gateway for indexing and one for the lookups, so their usage is counted apart
    (each under the same cap: the two together stay below 2 x `BUDGET_USD`)."""
    # ADR-031: LLM_GLOBAL_PRIMARY=openrouter records through OpenRouter; replay unaffected.
    primary = load_settings().llm_global_primary.value if mode is LlmMode.RECORD else None
    index_gw, index_usage = offline_gateway(
        mode, providers, BUDGET_USD, keep_recorded=True, global_primary=primary
    )
    lookup_gw, lookup_usage = offline_gateway(
        mode, providers, BUDGET_USD, keep_recorded=True, global_primary=primary
    )
    return index_gw, index_usage, lookup_gw, lookup_usage


async def _chunk_search(
    sessions: async_sessionmaker[AsyncSession],
    vectors: LlmGateway,
    cases: list[Case],
    customer_ids: dict[str, uuid.UUID],
    where: dict[uuid.UUID, tuple[str, str]],
) -> dict[str, Ranked]:
    """3.4's hybrid search over every section as a chunk: each case's top 3 per variant."""
    async with tenant_transaction(sessions, TENANT) as s:
        sources = await node_sources(s)
    await index_sources(sessions, vectors, TENANT, sources)
    every = len(sources)  # rank all sections, then keep the candidates': no cut-off effect
    kinds = (EmbeddingSource.DOCUMENT_NODE,)
    out: dict[str, Ranked] = {"vector": {}, "fts": {}, "hybrid": {}, "hybrid_all_documents": {}}
    for case in cases:
        query = await hybrid.embed_query(vectors, TENANT, case.query)
        async with tenant_transaction(sessions, TENANT) as s:
            trees = await lookup.candidate_trees(s, customer_ids[case.customer or ""])
            allowed = {n.id for t in trees for n in t.nodes}
            by_vector = await hybrid.vector_candidates(s, query, kinds, every)
            by_text = await hybrid.fts_candidates(s, case.query, kinds, every)
        mine_v = [k for k in by_vector if k[1] in allowed]
        mine_t = [k for k in by_text if k[1] in allowed]
        variants = {
            "vector": mine_v,
            "fts": mine_t,
            "hybrid": [k for k, _ in hybrid.rrf([mine_v, mine_t])],
            "hybrid_all_documents": [k for k, _ in hybrid.rrf([by_vector, by_text])],
        }
        for name, keys in variants.items():
            out[name][case.id] = [where[k[1]] for k in keys[:TOP]]
    return out


def _targets(results: dict[str, Any], proof: dict[str, Any]) -> dict[str, Any]:
    en, ar = results["english"], results["arabic"]
    return {
        "top3": {"target": TARGETS["top3"], "got": en["top3"], "met": en["top3"] >= 11},
        "top1": {"target": TARGETS["top1"], "got": en["top1"], "met": en["top1"] >= 9},
        "arabic_top3": {
            "target": TARGETS["arabic_top3"],
            "got": ar["top3"],
            "met": ar["top3"] >= 10,
        },
        "techmart_damage_window": {"met": proof["passed"]},
    }


async def evaluate(mode: LlmMode, calls: list[UsageRecord]) -> dict[str, Any]:
    if mode not in (LlmMode.REPLAY, LlmMode.RECORD):
        raise ValueError("replay, or record (real model calls)")
    cases, scope = load_cases()
    _check_cases(cases)
    providers = dict(providers_from_settings(load_settings())) if mode is LlmMode.RECORD else {}
    index_gw, index_usage, lookup_gw, lookup_usage = _llm_gateways(mode, providers)
    vectors, _ = offline_gateway(LlmMode.REPLAY, {}, Decimal(0))
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    ranked: Ranked = {}
    lookups: dict[str, dict[str, Any]] = {}
    try:
        await _drop(sessions)
        customer_ids = await _load(sessions)
        indexed = await index_corpus_documents(sessions, index_gw, MemoryObjectStore(), TENANT)
        file_of = {r.document_id: item.path.name for item, r in indexed}
        async with tenant_transaction(sessions, TENANT) as s:
            rows = await s.execute(text("SELECT id, document_id, section_no FROM document_nodes"))
            where = {r.id: (file_of[r.document_id], r.section_no) for r in rows}
        for case in cases:
            before = len(lookup_usage.rows)
            result = await lookup.find_clause(
                sessions,
                lookup_gw,
                TENANT,
                customer_ids[case.customer or ""],
                case.query,
                workflow_id=f"eval-pageindex:{case.id}",
            )
            ranked[case.id] = [(file_of[c.document_id], c.section_no) for c in result.clauses]
            mine = lookup_usage.rows[before:]
            lookups[case.id] = {
                "model_calls": result.model_calls,
                "dropped": list(result.dropped),
                "latency_ms": sum(r.latency_ms for r in mine),
                "first_text": result.clauses[0].text if result.clauses else "",
            }
        chunks = await _chunk_search(sessions, vectors, cases, customer_ids, where)
    finally:
        await _drop(sessions)
        await engine.dispose()
        for p in providers.values():
            await p.aclose()
    calls.extend(lookup_usage.rows)
    catalog = load_catalog()
    results = score(ranked, cases)
    first = ranked[PROOF_CASE][:1]
    proof = {
        "case": PROOF_CASE,
        "expected": "msa_01_techmart.pdf 7.3",
        "got": " ".join(first[0]) if first else None,
        "text_has": PROOF_WORDS,
        "passed": first == [("msa_01_techmart.pdf", "7.3")]
        # The PDF wraps lines anywhere ("within 7" / "Business Days"): compare words.
        and PROOF_WORDS in " ".join(lookups[PROOF_CASE]["first_text"].split()),
    }
    latencies = [x["latency_ms"] for x in lookups.values() if x["latency_ms"] > 0]
    return {
        "prompt": str(lookup.PROMPT),
        "summary_prompt": "summarize_section@v1",
        "scope": scope,
        "cases": len(cases),
        "results": results,
        "targets": _targets(results, proof),
        "techmart_damage_window": proof,
        "lookups": {
            "model_calls": sum(x["model_calls"] for x in lookups.values()),
            "two_call_lookups": sum(x["model_calls"] == 2 for x in lookups.values()),
            "dropped_picks": sum(len(x["dropped"]) for x in lookups.values()),
            "dropped_by_case": {k: x["dropped"] for k, x in lookups.items() if x["dropped"]},
            "cost_usd_live": str(live_cost(lookup_usage.rows, catalog)),
            "latency_ms_p50": percentile(latencies, 50),
            "latency_ms_p95": percentile(latencies, 95),
        },
        "indexing": {
            "documents": {
                item.path.name: {"nodes": r.nodes, "max_depth": r.max_depth, "fallback": r.fallback}
                for item, r in indexed
            },
            "nodes": sum(r.nodes for _, r in indexed),
            "summarized": sum(r.summarized for _, r in indexed),
            "cached": sum(r.cached for _, r in indexed),
            "extractive": sum(r.extractive for _, r in indexed),
            "summary_calls": len(index_usage.rows),
            "cost_usd_live": str(live_cost(index_usage.rows, catalog)),
        },
        "comparison": {name: score(r, cases) for name, r in chunks.items()},
        "outcome_by_line": {c.id: " ".join(" ".join(x) for x in ranked[c.id]) for c in cases},
        "cost_usd_this_run": {
            "indexing": str(index_usage.cost_usd),
            "lookups": str(lookup_usage.cost_usd),
        },
    }


async def record_vectors() -> dict[str, int]:
    """Embed (local model, record mode) every section chunk and query a replay needs."""
    from cashflow.llm.providers.local_embed import LocalEmbedder

    spec = load_catalog().embedding
    store = VectorStore(FIXTURES)
    docs: list[str] = []
    for d in corpus_documents():
        parsed = parse_pdf(d.path.read_bytes(), d.path.stem)
        docs += [node_document(n.section_no, n.title, n.text) for n in parsed.nodes]
    cases, _ = load_cases()
    wanted = {"document": docs, "query": [c.query for c in cases]}
    embedder = LocalEmbedder()
    gateway, _ = offline_gateway(LlmMode.RECORD, {}, Decimal(0), embedder=embedder)
    done: dict[str, int] = {}
    try:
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
                    ctx=CallContext(workflow_id="pageindex-eval-record"),
                )
            done[kind] = len(missing)
    finally:
        await embedder.aclose()
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record", "record-vectors"], default="replay")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # Arabic on a Windows console
    if args.mode == "record-vectors":
        print("recorded:", asyncio.run(record_vectors()))
        return 0
    calls: list[UsageRecord] = []
    r = asyncio.run(evaluate(LlmMode(args.mode), calls))
    print(json.dumps(r, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
