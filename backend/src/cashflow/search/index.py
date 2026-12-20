"""Keep the search index right: one vector per email or dispute, embedded once (phase 3.4).

    summary = await index_sources(sessions, gateway, tenant_id, sources)

For each source (an email or a dispute and the exact text that stands for it,
`cashflow.search.documents`):

1. **unchanged**: its row already holds a vector of this text by this model
   (`content_sha256` matches) → nothing happens, no model call;
2. **reused**: another row of the tenant holds a vector of exactly this text by this model
   (a forwarded email, a re-sent copy) → that vector is copied, no model call;
3. **embedded**: the rest, each distinct text once, through the gateway (`embed`,
   kind `document`), **outside** any transaction (a model call takes seconds on CPU);
4. one transaction writes the rows (upsert on `(tenant, kind, source, model)`; a row is
   only rewritten when its text changed) and, for disputes, `disputes.tsv` from the same
   text, so full-text search and the vector see one document.

The cache key is `(content_sha256, model)`: a new model re-embeds everything on purpose,
the same model never embeds the same text twice. Concurrent runs are harmless: the upsert
makes the last writer of the same text win with the same vector.

**Full text first, the vector second (P2-12, the 19 Dec review).** `disputes.tsv` is written
in its own transaction *before* any model call, so a dispute is found by keyword search even
when no vector can be made. Before, the vector came first: in a process without the local
model (`LOCAL_EMBEDDINGS=false`, the default image on EKS) the embedding failed, nothing was
written, and a new company's disputes were never searchable at all (`find_similar_cases`
runs on full text). Such a process now skips the vector cleanly (`text_only`, no failed
model call) instead of raising.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import DisputeClaimType, DisputeOutcome, EmbeddingSource
from cashflow.db.models.search import vector_literal
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.types import CallContext
from cashflow.mail.extract import EXTRACT_CLASSES
from cashflow.search.documents import (
    content_sha256,
    dispute_document,
    email_document,
    node_document,
)
from cashflow.tenancy.context import tenant_transaction

# Texts per gateway call: one `llm_usage` row each; the model batches 16 at a time inside.
EMBED_CHUNK = 64
# Both text-search configurations over the same text (as `email_messages.tsv`, 0014).
DISPUTE_TSV = "to_tsvector('english'::regconfig, :doc) || to_tsvector('arabic'::regconfig, :doc)"


@dataclass(frozen=True, slots=True)
class Source:
    kind: EmbeddingSource
    id: uuid.UUID
    text: str

    @property
    def sha256(self) -> str:
        return content_sha256(self.text)


@dataclass(frozen=True, slots=True)
class IndexSummary:
    embedded: int = 0  # texts sent to the model
    reused: int = 0  # vectors copied from a row with the same text
    unchanged: int = 0  # rows already right
    text_only: int = 0  # P2-12: full text written, no vector (no embedding model here)

    def __add__(self, other: IndexSummary) -> IndexSummary:
        return IndexSummary(
            self.embedded + other.embedded,
            self.reused + other.reused,
            self.unchanged + other.unchanged,
            self.text_only + other.text_only,
        )


_EXISTING = text(
    "SELECT source_id, content_sha256 FROM embeddings WHERE model = :model AND source_id IN :ids"
).bindparams(bindparam("ids", expanding=True))
_CACHED = text(
    "SELECT DISTINCT ON (content_sha256) content_sha256, embedding::text AS v FROM embeddings"
    " WHERE model = :model AND content_sha256 IN :shas"
).bindparams(bindparam("shas", expanding=True))
_UPSERT = text(
    "INSERT INTO embeddings (tenant_id, source_kind, source_id, content_sha256, model, embedding)"
    " VALUES (:tenant_id, :kind, :source_id, :sha, :model, CAST(CAST(:v AS text) AS vector))"
    " ON CONFLICT (tenant_id, source_kind, source_id, model) DO UPDATE"
    " SET content_sha256 = EXCLUDED.content_sha256, embedding = EXCLUDED.embedding,"
    " updated_at = now()"
    " WHERE embeddings.content_sha256 <> EXCLUDED.content_sha256"
)
_DISPUTE_TSV = text(f"UPDATE disputes SET tsv = {DISPUTE_TSV} WHERE id = :id")  # noqa: S608


@dataclass(frozen=True, slots=True)
class Plan:
    todo: list[Source]  # rows to write (new or changed text)
    new_texts: list[str]  # distinct texts to send to the model
    unchanged: int
    reused: int


def plan(sources: Sequence[Source], existing: dict[uuid.UUID, str], cached: dict[str, str]) -> Plan:
    """The cache rule, without a database: `existing` = source id → the sha256 of the text
    its row holds; `cached` = sha256 → a stored vector of that exact text (any source)."""
    todo = [x for x in sources if existing.get(x.id) != x.sha256]
    return Plan(
        todo=todo,
        new_texts=list(dict.fromkeys(x.text for x in todo if x.sha256 not in cached)),
        unchanged=len(sources) - len(todo),
        reused=sum(x.sha256 in cached for x in todo),
    )


async def index_sources(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    sources: Sequence[Source],
    *,
    workflow_id: str | None = None,
) -> IndexSummary:
    if not sources:
        return IndexSummary()
    disputes = [x for x in sources if x.kind is EmbeddingSource.DISPUTE]
    if disputes:  # full text first, whatever happens to the vector
        async with tenant_transaction(sessions, tenant_id) as s:
            for x in disputes:
                await s.execute(_DISPUTE_TSV, {"id": x.id, "doc": x.text})
    if not gateway.can_embed:
        return IndexSummary(text_only=len(sources))
    model = gateway.embedding_model
    async with tenant_transaction(sessions, tenant_id) as s:
        found = await s.execute(_EXISTING, {"model": model, "ids": [x.id for x in sources]})
        existing: dict[uuid.UUID, str] = {r.source_id: r.content_sha256 for r in found}
        shas = sorted({x.sha256 for x in sources})
        same = await s.execute(_CACHED, {"model": model, "shas": shas})
        cached: dict[str, str] = {r.content_sha256: r.v for r in same}
    work = plan(sources, existing, cached)
    vectors: dict[str, str] = dict(cached)
    ctx = CallContext(workflow_id=workflow_id)
    for start in range(0, len(work.new_texts), EMBED_CHUNK):
        chunk = work.new_texts[start : start + EMBED_CHUNK]
        result = await gateway.embed(tenant_id=tenant_id, texts=chunk, kind="document", ctx=ctx)
        for t, v in zip(chunk, result.vectors, strict=True):
            vectors[content_sha256(t)] = vector_literal(v)
    async with tenant_transaction(sessions, tenant_id) as s:
        for x in work.todo:
            await s.execute(
                _UPSERT,
                {
                    "tenant_id": tenant_id,
                    "kind": x.kind.value,
                    "source_id": x.id,
                    "sha": x.sha256,
                    "model": model,
                    "v": vectors[x.sha256],
                },
            )
    return IndexSummary(embedded=len(work.new_texts), reused=work.reused, unchanged=work.unchanged)


async def dispute_sources(
    session: AsyncSession, ids: Sequence[uuid.UUID] | None = None
) -> list[Source]:
    """The text of each dispute (all of the tenant's, or `ids`), as `dispute_document`."""
    sql = (
        "SELECT d.id, c.name, d.claim_type, d.outcome, d.notes FROM disputes d"
        " JOIN customers c ON c.id = d.customer_id"
    )
    params: dict[str, object] = {}
    statement = text(sql + " ORDER BY d.ref")
    if ids is not None:
        statement = text(sql + " WHERE d.id IN :ids ORDER BY d.ref").bindparams(
            bindparam("ids", expanding=True)
        )
        params["ids"] = list(ids)
    rows = (await session.execute(statement, params)).all()
    return [
        Source(
            EmbeddingSource.DISPUTE,
            r.id,
            dispute_document(
                customer_name=r.name,
                claim_type=DisputeClaimType(r.claim_type),
                outcome=DisputeOutcome(r.outcome) if r.outcome else None,
                notes=r.notes,
            ),
        )
        for r in rows
    ]


async def email_sources(
    session: AsyncSession, ids: Sequence[uuid.UUID] | None = None
) -> list[Source]:
    """The text of each searchable email (all, or `ids`): only the work classes the
    extractor reads (dispute, remittance, promise to pay, query). Spam and other are never
    indexed, so an injection email can't come back as a "similar case"."""
    sql = (
        "SELECT id, subject, body_text FROM email_messages"
        " WHERE classification IN :classes AND body_text IS NOT NULL"
    )
    params: dict[str, object] = {"classes": sorted(EXTRACT_CLASSES)}
    if ids is not None:
        sql += " AND id IN :ids"
        params["ids"] = list(ids)
    statement = text(sql + " ORDER BY received_at, id").bindparams(
        *(bindparam(name, expanding=True) for name in params)
    )
    rows = (await session.execute(statement, params)).all()
    return [
        Source(EmbeddingSource.EMAIL, r.id, email_document(r.subject, r.body_text)) for r in rows
    ]


async def node_sources(session: AsyncSession) -> list[Source]:
    """Every contract and policy section of the tenant as a chunk (`node_document`): the
    PageIndex eval embeds these for its side-by-side with hybrid search (3.5)."""
    rows = (
        await session.execute(
            text("SELECT id, section_no, title, text FROM document_nodes ORDER BY id")
        )
    ).all()
    return [
        Source(EmbeddingSource.DOCUMENT_NODE, r.id, node_document(r.section_no, r.title, r.text))
        for r in rows
    ]


async def index_tenant(
    sessions: async_sessionmaker[AsyncSession], gateway: LlmGateway, tenant_id: uuid.UUID
) -> dict[str, IndexSummary]:
    """Everything of one tenant (the backfill): its disputes, then its searchable emails."""
    async with tenant_transaction(sessions, tenant_id) as s:
        disputes = await dispute_sources(s)
        emails = await email_sources(s)
    return {
        "disputes": await index_sources(sessions, gateway, tenant_id, disputes),
        "emails": await index_sources(sessions, gateway, tenant_id, emails),
    }
