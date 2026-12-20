"""Hybrid search: vector + full-text, merged by Reciprocal Rank Fusion (phase 3.4).

    hits = await search(sessions, gateway, tenant_id, "TechMart damaged goods", ("dispute",))

**How one query runs** (`hybrid_search`, inside one tenant transaction, so RLS scopes all
of it):
1. **vector**: the query's vector (`embed`, kind `query`) against `embeddings` with the
   HNSW index, cosine distance, the 20 nearest of the asked kinds. `hnsw.iterative_scan =
   strict_order`: the index keeps scanning until 20 rows *of this tenant* are found (pgvector
   0.8; without it the index returns its first 40 neighbours of all tenants and the RLS
   filter can leave fewer);
2. **full text** over `disputes.tsv` / `email_messages.tsv`, ranked by `ts_rank_cd`, the top
   20. The query is parsed with the `arabic` configuration if it has Arabic letters, else
   `english`; both halves are in every `tsv` (migration 0014). **Any word matches**
   (`fts_match="any"`, the default): the query's lexemes joined by OR, so a question
   ("What resolution was given for ...") finds documents without every one of its words, and
   `ts_rank_cd` puts the ones with more of them, closer together, first. `"all"` is
   `websearch_to_tsquery` (every word must be there; quotes and `-word` work): the first
   version, kept for the eval's side-by-side, where AND found 0.29 of the English cases'
   disputes (BLUEPRINT "as built (3.4)");
3. **RRF, k = 60** (Cormack et al. 2009): each candidate scores Σ 1 / (60 + its rank in each
   list it is in). Only ranks count, not raw scores, so a cosine distance and a `ts_rank_cd`
   never have to be put on one scale. The top `k` (5) are returned.

**Results are structured fields only** (ADR-008, defence layer 4): `DisputeHit` and
`EmailHit` have no text field at all, not the analyst's notes, not an email's subject or
body, so an old malicious email can't reach the dispute agent through search. An email hit
carries its validated agent view (`EmailFactsForAgents`, no quoted text) or nothing.
Only searchable emails come back (the work classes; spam and other never), and every hit is
joined back to its source row.

`mode` = `vector` or `fts` runs one half alone through the same code (the eval's ablation).

**One customer's disputes** (`of_customer`, P2-13, the 19 Dec review): the customer filter is
**inside** both halves' queries (and `exclude` drops the dispute being decided), so each half
ranks only that customer's disputes. Filtering after the top 20 of the whole tenant let
other customers' disputes fill the list and hide this customer's own history.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import (
    DisputeClaimType,
    DisputeOutcome,
    DisputeStatus,
    EmailClassification,
    EmbeddingSource,
)
from cashflow.db.models.search import vector_literal
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import EmailFactsForAgents
from cashflow.llm.types import CallContext
from cashflow.mail.extract import EXTRACT_CLASSES, agent_view
from cashflow.tenancy.context import tenant_transaction

RRF_K = 60  # the constant of the original paper; standard in Elasticsearch, OpenSearch
CANDIDATES = 20  # per method; RRF needs more than k from each list to reorder anything
DEFAULT_K = 5
EF_SEARCH = 100  # HNSW candidate list per scan step (pgvector default 40)
ARABIC_LETTERS = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
Mode = Literal["hybrid", "vector", "fts"]
FtsMatch = Literal["any", "all"]
Key = tuple[EmbeddingSource, uuid.UUID]


@dataclass(frozen=True, slots=True)
class DisputeHit:
    """A past dispute as search returns it: facts and ids, no text (layer 4)."""

    kind: Literal["dispute"]
    id: uuid.UUID
    ref: str  # D-001
    customer_id: uuid.UUID
    customer_name: str  # from `customers` (our master data), not from any email
    invoice_number: str | None
    claim_type: DisputeClaimType
    status: DisputeStatus
    outcome: DisputeOutcome | None
    claimed_amount: Decimal | None  # 3.6: NULL when the customer named no amount
    resolved_amount: Decimal | None
    opened_on: dt.date
    resolved_on: dt.date | None


@dataclass(frozen=True, slots=True)
class EmailHit:
    """An email as search returns it: its class, when, and its validated facts (or None
    when its facts failed the grounding check or were never extracted). Never its text."""

    kind: Literal["email"]
    id: uuid.UUID
    classification: EmailClassification
    received_at: dt.datetime
    facts: EmailFactsForAgents | None


@dataclass(frozen=True, slots=True)
class NodeHit:
    """A contract or policy section as a chunk (3.5: only the PageIndex eval's comparison
    searches these; clauses are found by `cashflow.documents.lookup`)."""

    kind: Literal["document_node"]
    id: uuid.UUID
    document_id: uuid.UUID
    section_no: str
    title: str


@dataclass(frozen=True, slots=True)
class SearchHit:
    item: DisputeHit | EmailHit | NodeHit
    score: float  # the RRF score
    vector_rank: int | None  # 1-based rank in each list, None if not in it
    fts_rank: int | None


@dataclass(frozen=True, slots=True)
class QueryVector:
    model: str
    values: tuple[float, ...]


def rrf(rankings: Sequence[Sequence[Key]], k: int = RRF_K) -> list[tuple[Key, float]]:
    """Reciprocal Rank Fusion: Σ 1 / (k + rank) over the lists a key is in (rank from 1).
    Ties keep the order of the best single rank, then the first list's order."""
    scores: dict[Key, float] = {}
    best: dict[Key, tuple[int, int]] = {}
    for which, ranking in enumerate(rankings):
        for rank, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            best[key] = min(best.get(key, (rank, which)), (rank, which))
    return sorted(scores.items(), key=lambda kv: (-kv[1], best[kv[0]]))


def query_config(query: str) -> str:
    """The text-search configuration a query is parsed with."""
    return "arabic" if ARABIC_LETTERS.search(query) else "english"


_VECTOR = text(
    "SELECT source_kind, source_id FROM embeddings"
    " WHERE model = :model AND source_kind IN :kinds"
    " ORDER BY embedding <=> CAST(CAST(:q AS text) AS vector) LIMIT :n"
).bindparams(bindparam("kinds", expanding=True))
_VECTOR_OF_CUSTOMER = text(
    "SELECT e.source_kind, e.source_id FROM embeddings e"
    " JOIN disputes d ON d.id = e.source_id"
    " WHERE e.model = :model AND e.source_kind = 'dispute'"
    " AND d.customer_id = :customer AND d.id <> ALL(CAST(:exclude AS uuid[]))"
    " ORDER BY e.embedding <=> CAST(CAST(:q AS text) AS vector) LIMIT :n"
)
_FTS_OF_CUSTOMER = (
    "SELECT 'dispute' AS kind, id, ts_rank_cd(tsv, w.q) AS r"
    " FROM disputes, (SELECT {tsq} AS q) AS w WHERE tsv @@ w.q"
    " AND customer_id = :customer AND id <> ALL(CAST(:exclude AS uuid[]))"
)


@dataclass(frozen=True, slots=True)
class OfCustomer:
    """Search only this customer's disputes, never the ones in `exclude` (P2-13)."""

    customer_id: uuid.UUID
    exclude: tuple[uuid.UUID, ...] = ()


# The tsquery for each match rule. "any": the query's own lexemes (parsed and stemmed by the
# configuration), each quoted, joined by `|`; no lexeme (only stop words) matches nothing.
_TSQUERY: dict[FtsMatch, str] = {
    "all": "websearch_to_tsquery(CAST(:cfg AS regconfig), :query)",
    "any": (
        "(SELECT CAST(coalesce(string_agg(quote_literal(l), ' | '), '') AS tsquery)"
        " FROM unnest(tsvector_to_array(to_tsvector(CAST(:cfg AS regconfig), :query))) AS l)"
    ),
}
_FTS = {
    EmbeddingSource.DISPUTE: (
        "SELECT 'dispute' AS kind, id, ts_rank_cd(tsv, w.q) AS r"
        " FROM disputes, (SELECT {tsq} AS q) AS w WHERE tsv @@ w.q"
    ),
    EmbeddingSource.EMAIL: (
        "SELECT 'email' AS kind, id, ts_rank_cd(tsv, w.q) AS r"
        " FROM email_messages, (SELECT {tsq} AS q) AS w"
        " WHERE tsv @@ w.q AND classification IN :classes"
    ),
    EmbeddingSource.DOCUMENT_NODE: (
        "SELECT 'document_node' AS kind, id, ts_rank_cd(tsv, w.q) AS r"
        " FROM document_nodes, (SELECT {tsq} AS q) AS w WHERE tsv @@ w.q"
    ),
}
_DISPUTES = text(
    "SELECT d.id, d.ref, d.customer_id, c.name AS customer_name, i.number AS invoice_number,"
    " d.claim_type, d.status, d.outcome, d.claimed_amount, d.resolved_amount, d.opened_on,"
    " d.resolved_on FROM disputes d JOIN customers c ON c.id = d.customer_id"
    " LEFT JOIN invoices i ON i.id = d.invoice_id WHERE d.id IN :ids"
).bindparams(bindparam("ids", expanding=True))
_NODES = text(
    "SELECT id, document_id, section_no, title FROM document_nodes WHERE id IN :ids"
).bindparams(bindparam("ids", expanding=True))
_EMAILS = text(
    "SELECT e.id, e.classification, e.received_at, f.facts, f.is_valid FROM email_messages e"
    " LEFT JOIN extracted_email_facts f ON f.email_id = e.id"
    " WHERE e.id IN :ids AND e.classification IN :classes"
).bindparams(bindparam("ids", expanding=True), bindparam("classes", expanding=True))


async def vector_candidates(
    session: AsyncSession,
    query: QueryVector,
    kinds: Sequence[EmbeddingSource],
    n: int,
    of: OfCustomer | None = None,
) -> list[Key]:
    await session.execute(text("SELECT set_config('hnsw.iterative_scan', 'strict_order', true)"))
    await session.execute(
        text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(EF_SEARCH)}
    )
    if of is not None:
        rows = await session.execute(
            _VECTOR_OF_CUSTOMER,
            {
                "model": query.model,
                "customer": of.customer_id,
                "exclude": list(of.exclude),
                "q": vector_literal(query.values),
                "n": n,
            },
        )
        return [(EmbeddingSource(r.source_kind), r.source_id) for r in rows]
    rows = await session.execute(
        _VECTOR,
        {
            "model": query.model,
            "kinds": [k.value for k in kinds],
            "q": vector_literal(query.values),
            "n": n,
        },
    )
    return [(EmbeddingSource(r.source_kind), r.source_id) for r in rows]


async def fts_candidates(
    session: AsyncSession,
    query: str,
    kinds: Sequence[EmbeddingSource],
    n: int,
    match: FtsMatch = "any",
    of: OfCustomer | None = None,
) -> list[Key]:
    params: dict[str, object] = {"cfg": query_config(query), "query": query, "n": n}
    if of is not None:
        params |= {"customer": of.customer_id, "exclude": list(of.exclude)}
        parts = [_FTS_OF_CUSTOMER.format(tsq=_TSQUERY[match])]
    else:
        parts = [_FTS[k].format(tsq=_TSQUERY[match]) for k in kinds]
    sql = " UNION ALL ".join(parts) + " ORDER BY r DESC, id LIMIT :n"
    statement = text(sql)
    if EmbeddingSource.EMAIL in kinds:
        params["classes"] = sorted(EXTRACT_CLASSES)
        statement = statement.bindparams(bindparam("classes", expanding=True))
    rows = await session.execute(statement, params)
    return [(EmbeddingSource(r.kind), r.id) for r in rows]


async def _hydrate(
    session: AsyncSession, keys: Sequence[Key]
) -> dict[Key, DisputeHit | EmailHit | NodeHit]:
    found: dict[Key, DisputeHit | EmailHit | NodeHit] = {}
    dispute_ids = [i for kind, i in keys if kind is EmbeddingSource.DISPUTE]
    email_ids = [i for kind, i in keys if kind is EmbeddingSource.EMAIL]
    node_ids = [i for kind, i in keys if kind is EmbeddingSource.DOCUMENT_NODE]
    if node_ids:
        for r in await session.execute(_NODES, {"ids": node_ids}):
            found[(EmbeddingSource.DOCUMENT_NODE, r.id)] = NodeHit(
                kind="document_node",
                id=r.id,
                document_id=r.document_id,
                section_no=r.section_no,
                title=r.title,
            )
    if dispute_ids:
        for r in await session.execute(_DISPUTES, {"ids": dispute_ids}):
            found[(EmbeddingSource.DISPUTE, r.id)] = DisputeHit(
                kind="dispute",
                id=r.id,
                ref=r.ref,
                customer_id=r.customer_id,
                customer_name=r.customer_name,
                invoice_number=r.invoice_number,
                claim_type=DisputeClaimType(r.claim_type),
                status=DisputeStatus(r.status),
                outcome=DisputeOutcome(r.outcome) if r.outcome else None,
                claimed_amount=r.claimed_amount,
                resolved_amount=r.resolved_amount,
                opened_on=r.opened_on,
                resolved_on=r.resolved_on,
            )
    if email_ids:
        params = {"ids": email_ids, "classes": sorted(EXTRACT_CLASSES)}
        for r in await session.execute(_EMAILS, params):
            facts = agent_view(r.facts, r.is_valid) if r.facts is not None else None
            found[(EmbeddingSource.EMAIL, r.id)] = EmailHit(
                kind="email",
                id=r.id,
                classification=EmailClassification(r.classification),
                received_at=r.received_at,
                facts=facts,
            )
    return found


async def hybrid_search(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    query: str,
    query_vector: QueryVector,
    kinds: Sequence[EmbeddingSource],
    k: int = DEFAULT_K,
    *,
    mode: Mode = "hybrid",
    fts_match: FtsMatch = "any",
    of: OfCustomer | None = None,
) -> list[SearchHit]:
    """The top `k` of the tenant's disputes and/or emails for `query` (with `of`: only that
    customer's disputes). `session` must be the tenant's transaction (`tenant_transaction`):
    this checks it, then RLS does the rest."""
    current = await session.scalar(text("SELECT current_setting('app.tenant_id', true)"))
    if current != str(tenant_id):
        raise PermissionError("hybrid_search needs the tenant's own transaction")
    if not kinds:
        return []
    if of is not None and tuple(kinds) != (EmbeddingSource.DISPUTE,):
        raise ValueError("a customer filter searches disputes only")
    by_vector = (
        await vector_candidates(session, query_vector, kinds, CANDIDATES, of)
        if mode != "fts"
        else []
    )
    by_text = (
        await fts_candidates(session, query, kinds, CANDIDATES, fts_match, of)
        if mode != "vector"
        else []
    )
    fused = rrf([by_vector, by_text])
    items = await _hydrate(session, [key for key, _ in fused])
    vector_rank = {key: n for n, key in enumerate(by_vector, start=1)}
    text_rank = {key: n for n, key in enumerate(by_text, start=1)}
    hits = [
        SearchHit(items[key], round(score, 6), vector_rank.get(key), text_rank.get(key))
        for key, score in fused
        if key in items  # joined back to a live, searchable source
    ]
    return hits[:k]


async def embed_query(gateway: LlmGateway, tenant_id: uuid.UUID, query: str) -> QueryVector:
    result = await gateway.embed(
        tenant_id=tenant_id, texts=[query], kind="query", ctx=CallContext()
    )
    return QueryVector(result.model, result.vectors[0])


async def search(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    query: str,
    kinds: Sequence[EmbeddingSource],
    k: int = DEFAULT_K,
    *,
    mode: Mode = "hybrid",
    of: OfCustomer | None = None,
) -> list[SearchHit]:
    """Embed the query (outside any transaction), then search in the tenant's transaction."""
    vector = await embed_query(gateway, tenant_id, query) if mode != "fts" else None
    async with tenant_transaction(sessions, tenant_id) as s:
        return await hybrid_search(
            s,
            tenant_id,
            query,
            vector or QueryVector(gateway.embedding_model, ()),
            kinds,
            k,
            mode=mode,
            of=of,
        )
