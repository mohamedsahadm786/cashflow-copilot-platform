"""Phase 3.5 against the real Postgres (RLS, the CHECKs), summaries and navigation from the
recordings: the demo tenant's 13 PDFs indexed as `make demo` indexes them, and the TechMart
damage question answered by `find_clause` through the production gateway in replay.
(Migration 0015 up/down and "the models match the database" are `test_migrations.py`'s
generic tests; forced RLS on every tenant table is `test_rls.py`'s.)
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind, DocumentKind, LlmMode
from cashflow.documents import lookup
from cashflow.documents.corpus import index_corpus_documents
from cashflow.documents.index import object_key
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app, settings_for_tests

pytestmark = pytest.mark.integration

TABLES = (
    "llm_usage",
    "document_nodes",
    "documents",
    "outbox",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "connections",
)
# rag-p-001, as the eval asks it (its navigation answer is recorded).
TECHMART_DAMAGE = "What is TechMart's damage claim notification window?"
TECHMART = "TechMart Electronics LLC"


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Demo:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID, store: MemoryObjectStore) -> None:
        self.app, self.tenant_id, self.store = app, tenant_id, store
        self.gateway: LlmGateway = build_gateway(
            settings_for_tests(llm_mode=LlmMode.REPLAY),
            app.state.sessionmaker,
            app.state.redis,
            providers={},
        )

    async def rows(self, sql: str, tenant: uuid.UUID | None = None, **params: Any) -> list[Any]:
        async with tenant_transaction(self.app.state.sessionmaker, tenant or self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def customer(self, name: str) -> uuid.UUID:
        (row,) = await self.rows("SELECT id FROM customers WHERE name = :n", n=name)
        customer_id: uuid.UUID = row.id
        return customer_id


async def _tenant(app: FastAPI, prefix: str) -> uuid.UUID:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"{prefix}-{tid.hex[:8]}"},
        )
    return tid


@pytest.fixture
async def demo() -> AsyncIterator[Demo]:
    async with running_app() as app:
        await app.state.redis.flushdb()
        tid = await _tenant(app, "doc")
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            conn = await create_connection(
                s,
                kms_from_settings(app.state.settings),
                tenant_id=tid,
                kind=ConnectionKind.ODOO,
                display_name="Rimalcrest Odoo (demo)",
                config={"url": "fake://corpus", "database": "rimalcrest"},
                secret=secrets.token_urlsafe(16),
            )
        await run_erp_sync(app.state.sessionmaker, tid, conn.id, FakeErpConnector())
        d = Demo(app, tid, MemoryObjectStore())
        yield d
        await drop_tenant(app, tid, TABLES)
        await app.state.redis.flushdb()


async def test_indexing_the_demo_documents_from_replay(demo: Demo) -> None:
    sessions = demo.app.state.sessionmaker
    first = await index_corpus_documents(sessions, demo.gateway, demo.store, demo.tenant_id)
    assert first and all(not r.unchanged and not r.fallback and r.nodes for _, r in first)
    # The same clause in several MSAs is summarized once: later MSAs reuse the cache.
    assert sum(r.cached for _, r in first) > 0

    docs = await demo.rows(
        "SELECT d.kind, d.sha256, d.object_key, c.name FROM documents d"
        " LEFT JOIN customers c ON c.id = d.customer_id ORDER BY d.title"
    )
    assert len(docs) == len(first)
    msas = [d for d in docs if d.kind == DocumentKind.MSA.value]
    assert all(d.name is not None for d in msas)  # every MSA filed under its Buyer
    assert sum(d.name == TECHMART for d in msas) == 1
    assert all(d.name is None for d in docs if d.kind == DocumentKind.POLICY.value)
    for d in docs:  # the PDF is stored under the tenant's prefix, by its hash
        assert d.object_key == object_key(demo.tenant_id, d.sha256)
        assert d.object_key in demo.store.objects

    (row,) = await demo.rows(
        "SELECT n.title, n.page_start, n.depth, p.section_no AS parent, n.summary_prompt"
        " FROM document_nodes n JOIN documents d ON d.id = n.document_id"
        " JOIN customers c ON c.id = d.customer_id"
        " JOIN document_nodes p ON p.id = n.parent_id"
        " WHERE c.name = :n AND n.section_no = '7.3'",
        n=TECHMART,
    )
    assert (row.title, row.page_start, row.depth, row.parent) == ("Damaged Goods Claims", 4, 2, "7")
    assert row.summary_prompt == "summarize_section@v1"

    # Again: the same files and parser, so nothing is parsed, summarized or written.
    again = await index_corpus_documents(sessions, demo.gateway, demo.store, demo.tenant_id)
    assert all(r.unchanged and r.summarized == 0 for _, r in again)


async def test_find_clause_answers_the_techmart_damage_question_with_7_3(demo: Demo) -> None:
    sessions = demo.app.state.sessionmaker
    await index_corpus_documents(sessions, demo.gateway, demo.store, demo.tenant_id)
    techmart = await demo.customer(TECHMART)
    got = await lookup.find_clause(
        sessions,
        demo.gateway,
        demo.tenant_id,
        techmart,
        TECHMART_DAMAGE,
        workflow_id="t:dispute:test",
    )
    first = got.clauses[0]
    assert (first.section_no, first.title) == ("7.3", "Damaged Goods Claims")
    assert "TechMart" in first.document_title
    assert "within 7 Business Days of the delivery date" in " ".join(first.text.split())
    assert first.page_start == 4 and got.dropped == ()
    usage = await demo.rows(
        "SELECT task, workflow_id, quarantined FROM llm_usage WHERE prompt_name = 'navigate_tree'"
    )
    assert [(u.task, u.workflow_id, u.quarantined) for u in usage] == [
        ("extract", "t:dispute:test", False)
    ] * got.model_calls


async def test_the_candidates_are_the_customers_msa_and_the_policies_only(demo: Demo) -> None:
    sessions = demo.app.state.sessionmaker
    await index_corpus_documents(sessions, demo.gateway, demo.store, demo.tenant_id)
    techmart = await demo.customer(TECHMART)
    async with tenant_transaction(sessions, demo.tenant_id) as s:
        trees = await lookup.candidate_trees(s, techmart)
        no_customer = await lookup.candidate_trees(s, None)
    kinds = [t.kind for t in trees]
    assert kinds[0] is DocumentKind.MSA and kinds.count(DocumentKind.MSA) == 1
    assert "TechMart" in trees[0].title
    assert [t.handle for t in trees] == [f"D{n}" for n in range(1, len(trees) + 1)]
    policies = await demo.rows("SELECT count(*) AS n FROM documents WHERE kind = 'policy'")
    assert kinds.count(DocumentKind.POLICY) == policies[0].n
    assert [t.kind for t in no_customer] == [DocumentKind.POLICY] * policies[0].n


async def test_documents_and_their_trees_are_isolated_by_tenant(demo: Demo) -> None:
    sessions = demo.app.state.sessionmaker
    await index_corpus_documents(sessions, demo.gateway, demo.store, demo.tenant_id)
    other = await _tenant(demo.app, "doc-b")
    try:
        assert (await demo.rows("SELECT count(*) AS n FROM documents", other))[0].n == 0
        assert (await demo.rows("SELECT count(*) AS n FROM document_nodes", other))[0].n == 0
        (doc,) = await demo.rows("SELECT id, sha256 FROM documents LIMIT 1")
        own_key = object_key(demo.tenant_id, doc.sha256)
        # A row written for another tenant is refused (RLS WITH CHECK)...
        with pytest.raises(DBAPIError, match="row-level security"):
            async with tenant_transaction(sessions, other) as s:
                await s.execute(
                    text(
                        "INSERT INTO documents (tenant_id, kind, title, object_key, sha256,"
                        " page_count, parser_version) VALUES (:t, 'policy', 'x', :k, :h, 1, 1)"
                    ),
                    {"t": demo.tenant_id, "k": own_key, "h": "0" * 64},
                )
        # ...and so is an object key outside the row's own tenant prefix (CHECK).
        with pytest.raises(DBAPIError, match="object_key_in_tenant_prefix"):
            async with tenant_transaction(sessions, other) as s:
                await s.execute(
                    text(
                        "INSERT INTO documents (tenant_id, kind, title, object_key, sha256,"
                        " page_count, parser_version) VALUES (:t, 'policy', 'x', :k, :h, 1, 1)"
                    ),
                    {"t": other, "k": object_key(demo.tenant_id, "0" * 64), "h": "0" * 64},
                )
        # Another tenant's lookup sees no candidate at all: no model call, no clause.
        got = await lookup.find_clause(sessions, demo.gateway, other, None, TECHMART_DAMAGE)
        assert got.clauses == () and got.model_calls == 0
    finally:
        async with tenant_transaction(sessions, other) as s:
            await s.execute(text("DELETE FROM tenants"))
