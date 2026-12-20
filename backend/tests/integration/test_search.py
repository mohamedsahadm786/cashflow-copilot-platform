"""Phase 3.4 against the real Postgres (pgvector, FTS, RLS), vectors from the recordings.

The demo tenant as `make demo` + `make embed-backfill` build it: the corpus ERP synced
(customers, invoices), the 25 past disputes loaded, everything indexed through the
production gateway in replay (no model, no torch).
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import ConnectionKind, EmbeddingSource, LlmMode
from cashflow.disputes.history import corpus_past_disputes, load_past_disputes
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.search import hybrid
from cashflow.search.index import dispute_sources, index_sources, index_tenant
from cashflow.security.envelope import kms_from_settings
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app, settings_for_tests

pytestmark = pytest.mark.integration

TABLES = (
    "llm_usage",
    "embeddings",
    "disputes",
    "outbox",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "connections",
)
TECHMART_DAMAGED = "Has TechMart Electronics disputed damaged goods before?"  # rag-v-001
D001_NOTES_WORDS = "Jebel Ali CIF handover"  # in D-001's case notes, never in a result


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


class Demo:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID) -> None:
        self.app, self.tenant_id = app, tenant_id
        self.gateway: LlmGateway = build_gateway(
            settings_for_tests(llm_mode=LlmMode.REPLAY),
            app.state.sessionmaker,
            app.state.redis,
            providers={},
        )

    async def scalar(self, sql: str, tenant: uuid.UUID | None = None) -> Any:
        async with tenant_transaction(self.app.state.sessionmaker, tenant or self.tenant_id) as s:
            return (await s.execute(text(sql))).scalar_one()

    async def search(self, query: str, **kwargs: Any) -> list[hybrid.SearchHit]:
        return await hybrid.search(
            self.app.state.sessionmaker,
            self.gateway,
            self.tenant_id,
            query,
            (EmbeddingSource.DISPUTE,),
            **kwargs,
        )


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
        tid = await _tenant(app, "se")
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
        async with tenant_transaction(app.state.sessionmaker, tid) as s:
            await load_past_disputes(s, tid, corpus_past_disputes())
        d = Demo(app, tid)
        await index_tenant(app.state.sessionmaker, d.gateway, tid)
        yield d
        await drop_tenant(app, tid, TABLES)
        await app.state.redis.flushdb()


async def test_the_techmart_damaged_goods_query_finds_d001_and_d004(demo: Demo) -> None:
    hits = await demo.search(TECHMART_DAMAGED)
    refs = [h.item.ref for h in hits if isinstance(h.item, hybrid.DisputeHit)]
    assert len(refs) == 5
    assert set(refs[:2]) == {"D-001", "D-004"}
    first = hits[0]
    assert isinstance(first.item, hybrid.DisputeHit)
    assert first.item.customer_name == "TechMart Electronics LLC"
    assert first.item.claim_type == "damaged_goods"
    assert first.item.invoice_number in ("INV-2026-0010", "INV-2026-0011")  # joined, not text
    assert first.vector_rank is not None and first.fts_rank is not None  # both lists agreed
    # Layer 4: the analyst's notes are searched, never returned.
    assert D001_NOTES_WORDS not in repr(hits)


async def test_the_ablation_runs_the_same_code_with_one_half_off(demo: Demo) -> None:
    vector = await demo.search(TECHMART_DAMAGED, mode="vector")
    words = await demo.search(TECHMART_DAMAGED, mode="fts")
    assert all(h.fts_rank is None for h in vector)
    assert all(h.vector_rank is None for h in words)
    assert {"D-001", "D-004"} <= {
        h.item.ref for h in words if isinstance(h.item, hybrid.DisputeHit)
    }


async def test_without_an_embedding_model_a_dispute_is_still_found_by_its_words(
    demo: Demo,
) -> None:
    """P2-12: a live process with no local model (LOCAL_EMBEDDINGS=false, the EKS image)
    writes the full text first and skips the vector, instead of failing before either."""
    no_model = build_gateway(
        settings_for_tests(llm_mode=LlmMode.LIVE),
        demo.app.state.sessionmaker,
        demo.app.state.redis,
        providers={},
    )
    assert not no_model.can_embed and demo.gateway.can_embed  # replay has its vectors
    sm = demo.app.state.sessionmaker
    async with tenant_transaction(sm, demo.tenant_id) as s:
        await s.execute(
            text(
                "UPDATE disputes SET tsv = NULL, notes = notes || ' Jebel Ali forklift damage'"
                " WHERE ref = 'D-002'"
            )
        )
        d002 = await s.scalar(text("SELECT id FROM disputes WHERE ref = 'D-002'"))
        sources = await dispute_sources(s, [d002])
    errors_before = await demo.scalar(
        "SELECT count(*) FROM llm_usage WHERE status = 'provider_error'"
    )
    summary = await index_sources(sm, no_model, demo.tenant_id, sources)
    assert summary.text_only == 1 and summary.embedded == 0
    assert await demo.scalar("SELECT count(*) FROM disputes WHERE tsv IS NULL") == 0
    # no failed model call recorded for a step that was simply not possible here
    assert (
        await demo.scalar("SELECT count(*) FROM llm_usage WHERE status = 'provider_error'")
        == errors_before
    )
    hits = await demo.search("forklift damage Jebel Ali", mode="fts")
    assert "D-002" in {h.item.ref for h in hits if isinstance(h.item, hybrid.DisputeHit)}


async def test_one_customers_search_returns_only_its_disputes_and_never_the_excluded(
    demo: Demo,
) -> None:
    """P2-13: the customer filter is inside both halves (vector + full text)."""
    techmart = await demo.scalar("SELECT customer_id FROM disputes WHERE ref = 'D-001'")
    d001 = await demo.scalar("SELECT id FROM disputes WHERE ref = 'D-001'")
    hits = await demo.search(TECHMART_DAMAGED, of=hybrid.OfCustomer(techmart, (d001,)))
    items = [h.item for h in hits if isinstance(h.item, hybrid.DisputeHit)]
    assert items and all(i.customer_id == techmart for i in items)
    assert "D-001" not in {i.ref for i in items} and "D-004" in {i.ref for i in items}
    assert any(h.vector_rank is not None for h in hits)  # the vector half ran, filtered
    with pytest.raises(ValueError, match="disputes only"):
        await hybrid.search(
            demo.app.state.sessionmaker,
            demo.gateway,
            demo.tenant_id,
            TECHMART_DAMAGED,
            (EmbeddingSource.EMAIL,),
            of=hybrid.OfCustomer(techmart),
        )


async def test_other_customers_cannot_crowd_out_this_customers_history(
    demo: Demo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-13 (the 19 Dec review): with a top list of 3, filtering *after* it leaves some
    customer with nothing although it has a matching dispute; filtering inside finds it."""
    monkeypatch.setattr(hybrid, "CANDIDATES", 3)
    query = "damaged goods short delivery pricing"
    tenant_wide = await demo.search(query, mode="fts", k=3)
    shown = {h.item.customer_id for h in tenant_wide if isinstance(h.item, hybrid.DisputeHit)}
    async with tenant_transaction(demo.app.state.sessionmaker, demo.tenant_id) as s:
        rows = (await s.execute(text("SELECT DISTINCT customer_id FROM disputes"))).all()
    crowded = [r.customer_id for r in rows if r.customer_id not in shown]
    assert crowded, "the corpus has more customers with disputes than a top 3 can show"
    found = 0
    for customer in crowded:
        mine = await demo.search(query, mode="fts", of=hybrid.OfCustomer(customer))
        assert all(
            h.item.customer_id == customer for h in mine if isinstance(h.item, hybrid.DisputeHit)
        )
        found += bool(mine)
    assert found >= 1  # at least one crowded-out customer now gets its own history


async def test_an_arabic_query_finds_the_same_disputes(demo: Demo) -> None:
    hits = await demo.search("هل سبق أن رفعت TechMart Electronics نزاعاً بشأن بضائع تالفة؟")
    refs = {h.item.ref for h in hits if isinstance(h.item, hybrid.DisputeHit)}
    assert {"D-001", "D-004"} <= refs


async def test_indexing_again_embeds_nothing(demo: Demo) -> None:
    before = await demo.scalar("SELECT count(*) FROM llm_usage WHERE task = 'embed'")
    again = await index_tenant(demo.app.state.sessionmaker, demo.gateway, demo.tenant_id)
    assert (again["disputes"].embedded, again["disputes"].unchanged) == (0, 25)
    assert await demo.scalar("SELECT count(*) FROM llm_usage WHERE task = 'embed'") == before
    assert await demo.scalar("SELECT count(*) FROM embeddings") == 25
    assert await demo.scalar("SELECT count(*) FROM disputes WHERE tsv IS NULL") == 0


async def test_a_changed_dispute_is_embedded_again(demo: Demo) -> None:
    async with tenant_transaction(demo.app.state.sessionmaker, demo.tenant_id) as s:
        await s.execute(text("UPDATE disputes SET notes = notes || ' ' WHERE ref = 'D-002'"))
    # The new text has no recording: replay says so, instead of keeping a stale vector.
    with pytest.raises(Exception, match="no recorded vector"):
        await index_tenant(demo.app.state.sessionmaker, demo.gateway, demo.tenant_id)


async def test_tenant_b_sees_no_vectors_and_no_disputes(demo: Demo) -> None:
    other = await _tenant(demo.app, "sb")
    try:
        assert await demo.scalar("SELECT count(*) FROM embeddings") == 25
        assert await demo.scalar("SELECT count(*) FROM embeddings", other) == 0
        assert await demo.scalar("SELECT count(*) FROM disputes", other) == 0
        vector = await hybrid.embed_query(demo.gateway, demo.tenant_id, TECHMART_DAMAGED)
        async with tenant_transaction(demo.app.state.sessionmaker, other) as s:
            hits = await hybrid.hybrid_search(
                s, other, TECHMART_DAMAGED, vector, (EmbeddingSource.DISPUTE,)
            )
            assert hits == []
            # Another tenant's transaction can't be used to search as this tenant.
            with pytest.raises(PermissionError):
                await hybrid.hybrid_search(
                    s, demo.tenant_id, TECHMART_DAMAGED, vector, (EmbeddingSource.DISPUTE,)
                )
    finally:
        await drop_tenant(demo.app, other, ())


async def test_the_embeddings_table_refuses_a_wrong_dimension(demo: Demo) -> None:
    with pytest.raises(Exception, match="dimensions"):
        async with tenant_transaction(demo.app.state.sessionmaker, demo.tenant_id) as s:
            await s.execute(
                text(
                    "INSERT INTO embeddings (tenant_id, source_kind, source_id, content_sha256,"
                    " model, embedding) VALUES (:t, 'dispute', :i, :h, 'm', '[1,2,3]')"
                ),
                {"t": demo.tenant_id, "i": uuid.uuid4(), "h": "0" * 64},
            )
