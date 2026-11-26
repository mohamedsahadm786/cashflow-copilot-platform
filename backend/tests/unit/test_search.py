"""Phase 3.4 without a database or a model: RRF, the result types, the cache rule, the
query configuration, the gateway's `embed` record/replay, the documents."""

from __future__ import annotations

import dataclasses
import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import pytest

from cashflow.db.enums import (
    DisputeClaimType,
    DisputeOutcome,
    EmbeddingSource,
    LlmCallStatus,
    LlmMode,
    LlmTask,
)
from cashflow.db.models.search import EMBEDDING_DIM, Vector, vector_literal
from cashflow.llm.catalog import load_catalog
from cashflow.llm.fixtures import FixtureStore, decode_vector, encode_vector
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.prompts import PromptStore
from cashflow.llm.providers import EmbedResponse
from cashflow.llm.schemas import EmailFactsForAgents
from cashflow.llm.types import CallContext, FixtureMissing, ProviderUnavailable, SchemaError
from cashflow.search import hybrid
from cashflow.search.documents import (
    MAX_EMAIL_CHARS,
    content_sha256,
    dispute_document,
    email_document,
)
from cashflow.search.index import Source, plan
from tests.unit.test_llm_gateway import FakePolicies, FakeSpend, FakeUsage

TENANT = uuid.UUID("00000000-0000-7000-8000-0000000003a4")
NOW = dt.datetime(2026, 11, 26, 9, 0, tzinfo=dt.UTC)
CTX = CallContext(workflow_id="t:email:c:m")

# ---------------------------------------------------------------- RRF


def _key(n: int) -> hybrid.Key:
    return (EmbeddingSource.DISPUTE, uuid.UUID(int=n))


A, B, C, D = (_key(n) for n in range(1, 5))


def test_rrf_on_a_hand_example() -> None:
    """vector: A B C · text: C A D. With k = 60:
    A = 1/61 + 1/62 = 0.032522   C = 1/63 + 1/61 = 0.032266
    B = 1/62        = 0.016129   D = 1/63        = 0.015873"""
    fused = hybrid.rrf([[A, B, C], [C, A, D]])
    assert [key for key, _ in fused] == [A, C, B, D]
    scores = dict(fused)
    assert scores[A] == pytest.approx(1 / 61 + 1 / 62)
    assert scores[C] == pytest.approx(1 / 63 + 1 / 61)
    assert scores[B] == pytest.approx(1 / 62)
    assert scores[D] == pytest.approx(1 / 63)


def test_rrf_with_one_list_keeps_its_order_and_an_empty_list_changes_nothing() -> None:
    assert [key for key, _ in hybrid.rrf([[C, A, B], []])] == [C, A, B]
    assert hybrid.rrf([[], []]) == []


def test_rrf_ties_go_to_the_better_single_rank() -> None:
    # A is 1st in the vector list, B 1st in the text list: equal scores, the first list wins.
    assert [key for key, _ in hybrid.rrf([[A], [B]])] == [A, B]


# ---------------------------------------------------------------- defence layer 4

TEXT_NAMES = ("text", "body", "subject", "notes", "quoted", "content", "snippet", "excerpt")


@pytest.mark.parametrize(
    ("cls", "expected"),
    [
        (
            hybrid.DisputeHit,
            {
                "kind",
                "id",
                "ref",
                "customer_id",
                "customer_name",
                "invoice_number",
                "claim_type",
                "status",
                "outcome",
                "claimed_amount",
                "resolved_amount",
                "opened_on",
                "resolved_on",
            },
        ),
        (hybrid.EmailHit, {"kind", "id", "classification", "received_at", "facts"}),
        (hybrid.SearchHit, {"item", "score", "vector_rank", "fts_rank"}),
    ],
)
def test_a_search_result_has_no_text_field(cls: type, expected: set[str]) -> None:
    """The exact field list: a new field (say, the notes "for context") fails here and has
    to be argued for in review. None of them is named like free text."""
    names = {f.name for f in dataclasses.fields(cls)}
    assert names == expected
    assert not [n for n in names if any(word in n for word in TEXT_NAMES)]


def test_an_email_hit_carries_only_the_agent_view() -> None:
    assert "quoted_text" not in EmailFactsForAgents.model_fields
    hint = {f.name: f.type for f in dataclasses.fields(hybrid.EmailHit)}["facts"]
    assert "EmailFactsForAgents" in str(hint)


# ---------------------------------------------------------------- the query's configuration


@pytest.mark.parametrize(
    ("query", "config"),
    [
        ("Has TechMart Electronics disputed damaged goods before?", "english"),
        ("هل سبق أن رفعت TechMart Electronics نزاعاً بشأن بضائع تالفة؟", "arabic"),
        ("INV-2026-0076 شحنة تالفة", "arabic"),  # any Arabic letter
        ("ﻧﺰاع", "arabic"),  # presentation forms (copied from a PDF)
        ("24085", "english"),
    ],
)
def test_the_query_is_parsed_in_arabic_when_it_has_arabic_letters(query: str, config: str) -> None:
    assert hybrid.query_config(query) == config


def test_any_word_matching_ors_the_querys_own_lexemes() -> None:
    sql = hybrid._TSQUERY["any"]
    assert "tsvector_to_array(to_tsvector(CAST(:cfg AS regconfig), :query))" in sql
    assert "' | '" in sql and "quote_literal" in sql  # each lexeme quoted: no tsquery syntax
    assert hybrid._TSQUERY["all"].startswith("websearch_to_tsquery(CAST(:cfg AS regconfig)")


# ---------------------------------------------------------------- the cache rule


def _src(n: int, text: str, kind: EmbeddingSource = EmbeddingSource.EMAIL) -> Source:
    return Source(kind, uuid.UUID(int=n), text)


def test_unchanged_text_is_never_embedded_again() -> None:
    a = _src(1, "same text")
    work = plan([a], existing={a.id: a.sha256}, cached={a.sha256: "[0.1]"})
    assert (work.todo, work.new_texts, work.unchanged, work.reused) == ([], [], 1, 0)


def test_the_same_text_elsewhere_is_copied_not_embedded() -> None:
    a, b = _src(1, "forwarded copy"), _src(2, "forwarded copy")
    work = plan([b], existing={a.id: a.sha256}, cached={a.sha256: "[0.1]"})
    assert (work.todo, work.new_texts, work.reused) == ([b], [], 1)


def test_a_changed_text_is_embedded_and_two_copies_only_once() -> None:
    a, b, c = _src(1, "new words"), _src(2, "new words"), _src(3, "other")
    work = plan([a, b, c], existing={a.id: content_sha256("old words")}, cached={})
    assert work.todo == [a, b, c]
    assert work.new_texts == ["new words", "other"]


# ---------------------------------------------------------------- the gateway's embed


@dataclass
class FakeEmbedder:
    name: str = "local"
    dim: int = 4
    calls: list[tuple[list[str], str]] = field(default_factory=list)

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        revision: str,
        max_seq_length: int,
        batch_size: int,
        prompt: str,
    ) -> EmbedResponse:
        self.calls.append((list(texts), prompt))
        vectors = [[float(len(t)), 0.5, -0.25, float(i)][: self.dim] for i, t in enumerate(texts)]
        return EmbedResponse(vectors=vectors, input_tokens=7 * len(texts))

    async def aclose(self) -> None:
        return None


def _gateway(
    tmp_path: Path, mode: LlmMode, embedder: FakeEmbedder | None
) -> tuple[LlmGateway, FakeUsage]:
    base = load_catalog()
    spec = dataclasses.replace(base.embedding, dim=4, prompts={"query": "query: ", "document": ""})
    usage = FakeUsage()
    gateway = LlmGateway(
        mode=mode,
        catalog=dataclasses.replace(base, embedding=spec),
        prompts=PromptStore(),
        fixtures=FixtureStore(tmp_path),
        policies=FakePolicies(),
        spend=FakeSpend(),
        usage=usage,
        providers={},
        clock=lambda: NOW,
        embedder=embedder,
    )
    return gateway, usage


async def test_embed_record_then_replay_gives_the_same_vectors_without_the_model(
    tmp_path: Path,
) -> None:
    embedder = FakeEmbedder()
    recorder, _ = _gateway(tmp_path, LlmMode.RECORD, embedder)
    texts = ["TechMart damaged goods", "شحنة تالفة"]
    recorded = await recorder.embed(tenant_id=TENANT, texts=texts, kind="query", ctx=CTX)
    assert embedder.calls == [(texts, "query: ")]  # the model's query prefix, from the catalog

    replayer, usage = _gateway(tmp_path, LlmMode.REPLAY, None)
    replayed = await replayer.embed(tenant_id=TENANT, texts=texts, kind="query", ctx=CTX)
    assert replayed.vectors == recorded.vectors
    assert replayed.model == load_catalog().embedding.model
    (row,) = usage.rows
    assert (row.task, row.status, row.mode, row.cost_usd) == (
        LlmTask.EMBED,
        LlmCallStatus.OK,
        LlmMode.REPLAY,
        Decimal(0),
    )
    assert (row.provider, str(row.prompt), row.usage.input_tokens) == (
        "local",
        "embed_query@v1",
        14,
    )
    assert row.workflow_id == CTX.workflow_id and not row.quarantined


async def test_a_query_and_a_document_of_the_same_text_are_recorded_apart(tmp_path: Path) -> None:
    recorder, _ = _gateway(tmp_path, LlmMode.RECORD, FakeEmbedder())
    await recorder.embed(tenant_id=TENANT, texts=["x"], kind="query", ctx=CTX)
    replayer, _ = _gateway(tmp_path, LlmMode.REPLAY, None)
    with pytest.raises(FixtureMissing, match="document"):
        await replayer.embed(tenant_id=TENANT, texts=["x"], kind="document", ctx=CTX)


async def test_live_without_a_model_in_the_process_is_unavailable(tmp_path: Path) -> None:
    gateway, usage = _gateway(tmp_path, LlmMode.LIVE, None)
    with pytest.raises(ProviderUnavailable):
        await gateway.embed(tenant_id=TENANT, texts=["x"], kind="document", ctx=CTX)
    assert [r.status for r in usage.rows] == [LlmCallStatus.PROVIDER_ERROR]


async def test_vectors_of_the_wrong_size_are_refused(tmp_path: Path) -> None:
    gateway, usage = _gateway(tmp_path, LlmMode.LIVE, FakeEmbedder(dim=3))
    with pytest.raises(SchemaError):
        await gateway.embed(tenant_id=TENANT, texts=["x"], kind="document", ctx=CTX)
    assert [r.status for r in usage.rows] == [LlmCallStatus.SCHEMA_ERROR]


def test_a_recorded_vector_is_exactly_float32() -> None:
    values = [0.1, -0.333333, 1e-8, 0.0]
    back = decode_vector(encode_vector(values))
    assert back == pytest.approx(values, rel=1e-6)
    assert decode_vector(encode_vector(back)) == back  # float32 survives a round trip as is


def test_the_shipped_model_fits_the_column() -> None:
    assert load_catalog().embedding.dim == EMBEDDING_DIM
    assert Vector(EMBEDDING_DIM).get_col_spec() == f"VECTOR({EMBEDDING_DIM})"
    assert vector_literal((0.5, -1.0)) == "[0.5,-1.0]"


# ---------------------------------------------------------------- documents


def test_a_dispute_document_names_the_customer_claim_and_outcome_in_words() -> None:
    doc = dispute_document(
        customer_name="TechMart Electronics LLC",
        claim_type=DisputeClaimType.DAMAGED_GOODS,
        outcome=DisputeOutcome.PARTIAL_CREDIT,
        notes="3 units crushed.",
    )
    assert doc == (
        "Dispute with TechMart Electronics LLC: damaged goods. "
        "Outcome: partial credit note.\n3 units crushed."
    )


def test_an_email_document_is_subject_and_body_cut_at_the_cap() -> None:
    assert email_document("Re: INV-2026-0076", None) == "Re: INV-2026-0076\n"
    assert len(email_document("s", "x" * 10_000)) == MAX_EMAIL_CHARS
