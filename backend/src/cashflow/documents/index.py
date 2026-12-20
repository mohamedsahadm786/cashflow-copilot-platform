"""Store a contract or policy PDF and its section tree (phase 3.5).

    result = await index_document(sessions, gateway, store, tenant_id, pdf_bytes,
                                  kind=DocumentKind.MSA, customer_id=..., fallback_title="...")

In order (each model call **outside** any transaction, as in `cashflow.search.index`):
1. **unchanged**: the tenant already has this exact file (`sha256`) with a tree built by
   this parser version → nothing happens: no parse, no model call;
2. **parse** (`parse.parse_pdf`, no model);
3. **summaries**: the cached ones are read in one tenant transaction
   (`summary_key` + `summary_prompt`, any of the tenant's documents); the rest are written
   by the model (`summaries.summarize`);
4. **the PDF** goes to `tenants/{t}/documents/{sha256}.pdf` (the same bytes, the same key:
   writing it again is harmless);
5. **one transaction**: the `documents` row (upsert on `(tenant, sha256)`), its old nodes
   deleted, the new tree inserted parent-first. A failure anywhere leaves the previous tree
   (or none) in place, never half a tree.

The kind and the customer are the caller's: an MSA names the tenant's customer it belongs to
(`corpus.py` finds it for the demo by the Buyer named on the cover page).

`on_written` (P2-11, an upload from the web app): called with the session and the document's
id **inside** step 5's transaction (or, for an unchanged file, in a transaction of its own),
so the upload's own bookkeeping (status `ready`, the replaced document deleted, audit,
outbox) commits together with the tree: the dispute agent never sees both the old and the
new contract, or neither.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import DocumentKind
from cashflow.documents import summaries
from cashflow.documents.parse import PARSER_VERSION, ParsedDocument, parse_pdf
from cashflow.llm.gateway import LlmGateway
from cashflow.storage.objects import ObjectStore, tenant_prefix
from cashflow.tenancy.context import tenant_transaction

CONTENT_TYPE = "application/pdf"
OnWritten = Callable[[AsyncSession, uuid.UUID], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class IndexResult:
    document_id: uuid.UUID
    title: str
    unchanged: bool  # the same file and parser: nothing was done
    nodes: int
    max_depth: int
    fallback: bool  # no numbered heading: one node per page
    summarized: int  # sections sent to the model
    extractive: int  # of those, summaries cut from the text (the model's answer was invalid)
    cached: int  # summaries reused from the cache


def object_key(tenant_id: uuid.UUID, sha256: str) -> str:
    return f"{tenant_prefix(tenant_id)}documents/{sha256}.pdf"


_EXISTING = text(
    "SELECT d.id, d.title, d.parser_version,"
    " (SELECT count(*) FROM document_nodes n WHERE n.document_id = d.id) AS nodes,"
    " (SELECT coalesce(max(depth), 0) FROM document_nodes n WHERE n.document_id = d.id) AS depth,"
    " EXISTS (SELECT 1 FROM document_nodes n WHERE n.document_id = d.id"
    "         AND n.section_no LIKE 'p%') AS fallback"
    " FROM documents d WHERE d.sha256 = :sha"
)
_CACHED = text(
    "SELECT DISTINCT ON (summary_key) summary_key, summary FROM document_nodes"
    " WHERE summary_prompt = :prompt AND summary_key IN :keys"
).bindparams(bindparam("keys", expanding=True))
_UPSERT_DOCUMENT = text(
    "INSERT INTO documents (tenant_id, kind, customer_id, title, object_key, sha256,"
    " page_count, parser_version)"
    " VALUES (:t, :kind, :customer, :title, :key, :sha, :pages, :parser)"
    " ON CONFLICT (tenant_id, sha256) DO UPDATE SET kind = EXCLUDED.kind,"
    " customer_id = EXCLUDED.customer_id, title = EXCLUDED.title,"
    " page_count = EXCLUDED.page_count, parser_version = EXCLUDED.parser_version,"
    " updated_at = now() RETURNING id"
)
_INSERT_NODE = text(
    "INSERT INTO document_nodes (tenant_id, document_id, parent_id, position, section_no,"
    " title, summary, summary_key, summary_prompt, text, page_start, page_end, depth)"
    " VALUES (:t, :doc, :parent, :pos, :no, :title, :summary, :skey, :sprompt, :text,"
    " :p1, :p2, :depth) RETURNING id"
)


async def _cached_summaries(session: AsyncSession, keys: list[str]) -> dict[str, str]:
    if not keys:
        return {}
    rows = await session.execute(_CACHED, {"prompt": str(summaries.PROMPT), "keys": keys})
    return {r.summary_key: r.summary for r in rows}


async def _write_tree(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    doc: ParsedDocument,
    inputs: list[summaries.SummaryInput],
    written: dict[str, summaries.Summary],
) -> None:
    await session.execute(
        text("DELETE FROM document_nodes WHERE document_id = :d"), {"d": document_id}
    )
    ids: list[uuid.UUID] = []
    for position, (node, item) in enumerate(zip(doc.nodes, inputs, strict=True)):
        node_id = (
            await session.execute(
                _INSERT_NODE,
                {
                    "t": tenant_id,
                    "doc": document_id,
                    "parent": ids[node.parent] if node.parent is not None else None,
                    "pos": position,
                    "no": node.section_no,
                    "title": node.title,
                    "summary": written[item.key].text,
                    "skey": item.key,
                    "sprompt": written[item.key].source,
                    "text": node.text,
                    "p1": node.page_start,
                    "p2": node.page_end,
                    "depth": node.depth,
                },
            )
        ).scalar_one()
        ids.append(node_id)


async def index_document(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    store: ObjectStore,
    tenant_id: uuid.UUID,
    data: bytes,
    *,
    kind: DocumentKind,
    customer_id: uuid.UUID | None,
    fallback_title: str,
    workflow_id: str | None = None,
    on_written: OnWritten | None = None,
) -> IndexResult:
    if (kind is DocumentKind.MSA) != (customer_id is not None):
        raise ValueError("an MSA names its customer; a policy has none")
    sha = hashlib.sha256(data).hexdigest()
    async with tenant_transaction(sessions, tenant_id) as s:
        existing = (await s.execute(_EXISTING, {"sha": sha})).one_or_none()
    if existing is not None and existing.parser_version == PARSER_VERSION and existing.nodes:
        if on_written is not None:
            async with tenant_transaction(sessions, tenant_id) as s:
                await on_written(s, existing.id)
        return IndexResult(
            document_id=existing.id,
            title=existing.title,
            unchanged=True,
            nodes=existing.nodes,
            max_depth=existing.depth,
            fallback=existing.fallback,
            summarized=0,
            extractive=0,
            cached=0,
        )

    doc = parse_pdf(data, fallback_title)
    inputs = [summaries.summary_input(kind, doc, n) for n in doc.nodes]
    async with tenant_transaction(sessions, tenant_id) as s:
        cached = await _cached_summaries(s, sorted({i.key for i in inputs}))
    plan = summaries.summary_plan(inputs, cached)
    written = {k: summaries.Summary(v, str(summaries.PROMPT)) for k, v in cached.items()}
    written |= await summaries.summarize(gateway, tenant_id, plan.missing, workflow_id=workflow_id)

    key = object_key(tenant_id, sha)
    await store.put(tenant_id, key, data, CONTENT_TYPE)
    async with tenant_transaction(sessions, tenant_id) as s:
        document_id = (
            await s.execute(
                _UPSERT_DOCUMENT,
                {
                    "t": tenant_id,
                    "kind": kind.value,
                    "customer": customer_id,
                    "title": doc.title,
                    "key": key,
                    "sha": sha,
                    "pages": doc.page_count,
                    "parser": PARSER_VERSION,
                },
            )
        ).scalar_one()
        await _write_tree(s, tenant_id, document_id, doc, inputs, written)
        if on_written is not None:
            await on_written(s, document_id)
    return IndexResult(
        document_id=document_id,
        title=doc.title,
        unchanged=False,
        nodes=len(doc.nodes),
        max_depth=doc.max_depth,
        fallback=doc.fallback,
        summarized=len(plan.missing),
        extractive=sum(written[i.key].source == summaries.EXTRACTIVE for i in plan.missing),
        cached=plan.cached,
    )
