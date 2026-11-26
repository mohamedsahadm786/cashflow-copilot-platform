"""Phase 3.5 without a database: the PDF parser (on real corpus lines and PDFs), the summary
cache rule and its fallback, the answer schemas, and the navigation's checks (through the
real gateway, prompt and schema, with a scripted provider)."""

from __future__ import annotations

import json
import uuid
from collections import deque
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from cashflow.db.enums import DocumentKind, LlmMode
from cashflow.documents import lookup, summaries
from cashflow.documents.corpus import buyer_name, corpus_documents
from cashflow.documents.parse import (
    COVER,
    Heading,
    build_tree,
    heading,
    parse_pdf,
    strip_running_lines,
)
from cashflow.llm.catalog import load_catalog
from cashflow.llm.fixtures import FixtureStore
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.prompts import PromptStore
from cashflow.llm.schemas import SectionPicks, SectionSummary
from cashflow.llm.types import SchemaError
from tests.unit.test_llm_gateway import FakePolicies, FakeSpend, FakeUsage, ScriptedProvider

TENANT = uuid.UUID("00000000-0000-7000-8000-0000000003a5")


def _words(text: str) -> str:
    return " ".join(text.split())


# ---------------------------------------------------------------- headings
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # as they are in the corpus PDFs
        ("Section 7: Delivery and Acceptance", Heading("7", "Delivery and Acceptance")),
        ("7.3 Damaged Goods Claims", Heading("7.3", "Damaged Goods Claims")),
        ("4. Dunning Schedule", Heading("4", "Dunning Schedule")),
        (
            "4.1 Pre-Due Reminder (7 days before due date)",
            Heading("4.1", "Pre-Due Reminder (7 days before due date)"),
        ),
        ("10. Reporting Cadence", Heading("10", "Reporting Cadence")),
        # the variants other contracts use
        ("Clause 7.3 Damaged Goods Claims", Heading("7.3", "Damaged Goods Claims")),
        ("7.3. Damaged Goods Claims", Heading("7.3", "Damaged Goods Claims")),
        ("Section 7 Delivery and Acceptance", Heading("7", "Delivery and Acceptance")),
        ("Section 7 - Delivery and Acceptance", Heading("7", "Delivery and Acceptance")),
        ("ARTICLE 12 \u2014 General Provisions", Heading("12", "General Provisions")),
        ("  7.3   Damaged   Goods Claims ", Heading("7.3", "Damaged Goods Claims")),
    ],
)
def test_a_numbered_heading_is_found(line: str, expected: Heading) -> None:
    assert heading(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "7 business days from delivery",  # the MSA cover: a bare number is not a heading
        "1 January 2024",
        "1.5% per month on overdue amounts",
        "3.2",  # the policy cover's version number, alone on its line
        "10 Business Days of the delivery date as recorded on the signed Delivery Note.",
        "4.1 the buyer shall pay within the period.",  # a sentence, not a title
        "1. Send the reminder.",
        "Version 3.2",
        "Payment Terms:",
    ],
)
def test_text_that_only_starts_with_a_number_is_not_a_heading(line: str) -> None:
    assert heading(line) is None


# ---------------------------------------------------------------- the tree
def test_the_numbering_must_fit_the_tree_or_the_line_is_text() -> None:
    pages = [
        ["Acme Policy", "This policy covers ...", "1. Purpose", "Why we have it."],
        [
            "2. Process",
            "2.1 Intake",
            "Read it.",
            "1. Stray list item",  # not 3: text of 2.1
            "2.2 Review",
            "2.4 Skipped number",  # not 2.3: text of 2.2
            "3. Close",
            "4.1 Orphan",  # 4 was never opened: text of 3
        ],
    ]
    doc = build_tree(pages, "Acme Policy")
    got = [(n.section_no, n.depth, n.page_start, n.page_end) for n in doc.nodes]
    assert got == [
        (COVER, 1, 1, 1),
        ("1", 1, 1, 1),
        ("2", 1, 2, 2),
        ("2.1", 2, 2, 2),
        ("2.2", 2, 2, 2),
        ("3", 1, 2, 2),
    ]
    by_no = {n.section_no: n for n in doc.nodes}
    assert by_no[COVER].text == "Acme Policy\nThis policy covers ..."
    assert by_no["2.1"].text == "Read it.\n1. Stray list item"
    assert by_no["2.2"].text == "2.4 Skipped number"
    assert by_no["3"].text == "4.1 Orphan"
    assert by_no["2"].text == ""  # a heading with only subsections
    assert [doc.nodes[i].section_no for i in by_no["2"].children] == ["2.1", "2.2"]
    assert by_no["2.1"].parent == doc.nodes.index(by_no["2"])
    assert not doc.fallback and doc.max_depth == 2


def test_a_section_spans_the_pages_of_its_subsections() -> None:
    doc = build_tree([["Section 1: A", "1.1 B", "text"], ["more of 1.1"], ["1.2 C", "x"]], "T")
    by_no = {n.section_no: n for n in doc.nodes}
    assert (by_no["1"].page_start, by_no["1"].page_end) == (1, 3)
    assert (by_no["1.1"].page_start, by_no["1.1"].page_end) == (1, 2)
    assert COVER not in by_no  # nothing before the first heading


def test_no_numbered_heading_means_one_node_per_page() -> None:
    doc = build_tree([["Welcome", "Our terms are simple."], [], ["Contact us."]], "Leaflet")
    assert doc.fallback
    assert [(n.section_no, n.title, n.text) for n in doc.nodes] == [
        ("p1", "Page 1", "Welcome\nOur terms are simple."),
        ("p3", "Page 3", "Contact us."),
    ]


def test_running_heads_and_feet_are_removed_but_the_same_words_in_the_body_stay() -> None:
    head = ["Rimalcrest Distribution LLC \u2014 INTERNAL DOCUMENT", "Collections Policy"]
    pages = [
        [*head, "Page 1", "RIMALCREST DISTRIBUTION LLC", "Collections Policy", "Page 1 of 3"],
        [*head, "Page 2", "1. Purpose", "Body", "Page 2 of 3"],
        [*head, "Page 3", "2. Scope", "Body", "Page 3 of 3"],
    ]
    cleaned = strip_running_lines(pages)
    assert cleaned == [
        ["RIMALCREST DISTRIBUTION LLC", "Collections Policy"],  # the cover's own title stays
        ["1. Purpose", "Body"],  # "Body" ends 2 of 3 pages: not enough to be a footer
        ["2. Scope", "Body"],
    ]


def test_symbol_font_bullets_become_bullets() -> None:
    doc = build_tree(strip_running_lines([["1. Triggers", "\uf0b7 Invoice overdue"]]), "T")
    assert doc.nodes[0].text == "\u2022 Invoice overdue"


# ---------------------------------------------------------------- the real PDFs
CORPUS = corpus_documents()
TECHMART = next(d for d in CORPUS if d.path.name == "msa_01_techmart.pdf")


def test_the_techmart_msa_has_its_damage_clause_at_7_3() -> None:
    doc = parse_pdf(TECHMART.path.read_bytes(), TECHMART.path.stem)
    by_no = {n.section_no: n for n in doc.nodes}
    clause = by_no["7.3"]
    assert clause.title == "Damaged Goods Claims"
    assert doc.nodes[cast(int, clause.parent)].section_no == "7"
    assert clause.page_start == 4
    assert "within 7 Business Days of the delivery date" in _words(clause.text)
    assert doc.title == "MSA \u2014 Rimalcrest Distribution LLC and TechMart Electronics LLC"
    # The running head is gone from every section's text.
    assert all("FOR AUTHORISED PARTIES ONLY" not in n.text for n in doc.nodes)


@pytest.mark.parametrize("item", CORPUS, ids=[d.path.name for d in CORPUS])
def test_every_corpus_pdf_parses_into_a_numbered_tree(item: Any) -> None:
    doc = parse_pdf(item.path.read_bytes(), item.path.stem)
    numbers = [n.section_no for n in doc.nodes]
    assert not doc.fallback
    assert numbers[0] == COVER
    assert len(set(numbers)) == len(numbers)
    assert 1 <= doc.max_depth <= 2
    assert all(n.text or n.children for n in doc.nodes)  # nothing empty and childless


def test_the_buyer_of_an_msa_is_read_from_its_cover_page() -> None:
    assert buyer_name(TECHMART.path.read_bytes()) == "TechMart Electronics LLC"
    policy = next(d for d in CORPUS if d.kind is DocumentKind.POLICY)
    with pytest.raises(ValueError, match="no Buyer"):
        buyer_name(policy.path.read_bytes())


# ---------------------------------------------------------------- summaries
def _summary_inputs(title: str) -> list[summaries.SummaryInput]:
    doc = build_tree([["Section 1: Payment", "1.1 Due Date", "Pay in 30 days."]], title)
    return [summaries.summary_input(DocumentKind.MSA, doc, n) for n in doc.nodes]


def test_the_same_clause_in_two_documents_is_one_summary_input() -> None:
    a, b = _summary_inputs("MSA with A"), _summary_inputs("MSA with B")
    assert [i.key for i in a] == [i.key for i in b]  # the document title is not part of it
    assert a[0].variables["subsections"] == "1.1 Due Date"  # a parent: its subsections
    assert a[0].variables["text"] == "(no text of its own)"


def test_the_cache_rule() -> None:
    parent, child = _summary_inputs("T")
    plan = summaries.summary_plan([parent, child, child], {child.key: "cached"})
    assert [i.key for i in plan.missing] == [parent.key]  # each missing input once
    assert plan.cached == 2


class CountingGateway:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    async def complete(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if self.error is not None:
            raise self.error

        class Result:
            value = SectionSummary(summary="Sets the payment due date.")

        return Result()


async def test_a_cache_hit_makes_no_model_call() -> None:
    inputs = _summary_inputs("T")
    plan = summaries.summary_plan(inputs, {i.key: "cached" for i in inputs})
    gw = CountingGateway()
    assert await summaries.summarize(cast(LlmGateway, gw), TENANT, plan.missing) == {}
    assert gw.calls == []
    got = await summaries.summarize(cast(LlmGateway, gw), TENANT, inputs[:1])
    assert len(gw.calls) == 1 and gw.calls[0]["prompt"] == summaries.PROMPT
    assert got[inputs[0].key] == summaries.Summary(
        "Sets the payment due date.", "summarize_section@v1"
    )
    assert not gw.calls[0]["ctx"].quarantined  # the tenant's own documents


async def test_an_answer_invalid_after_the_repair_gets_an_extractive_summary() -> None:
    doc = build_tree([["1. Terms", " ".join(f"w{i}" for i in range(80))]], "T")
    item = summaries.summary_input(DocumentKind.POLICY, doc, doc.nodes[0])
    gw = CountingGateway(SchemaError("still invalid"))
    got = (await summaries.summarize(cast(LlmGateway, gw), TENANT, [item]))[item.key]
    assert got.source == summaries.EXTRACTIVE
    assert got.text.startswith("Terms: w0 w1") and got.text.endswith("w58 ...")
    assert len(got.text.split()) == 61  # 60 words and the ellipsis


def test_a_summary_has_at_most_60_words() -> None:
    assert SectionSummary(summary="  two \n words ").summary == "two words"
    with pytest.raises(ValidationError, match="61 words"):
        SectionSummary(summary=" ".join(["word"] * 61))


# ---------------------------------------------------------------- navigation
def _node(
    no: str, title: str, depth: int, parent: lookup.TreeNode | None = None, text: str = ""
) -> lookup.TreeNode:
    return lookup.TreeNode(
        id=uuid.uuid4(),
        parent_id=parent.id if parent else None,
        section_no=no,
        title=title,
        summary=f"summary of {title}",
        text=text or f"text of {title}",
        page_start=depth,
        page_end=depth + 1,
        depth=depth,
    )


def _msa() -> lookup.Tree:
    s7 = _node("7", "Delivery and Acceptance", 1, text="")
    s73 = _node("7.3", "Damaged Goods Claims", 2, s7, "Notify within 7 Business Days.")
    s731 = _node("7.3.1", "Photographs", 3, s73, "Send photos.")
    return lookup.Tree(
        "D1",
        uuid.uuid4(),
        DocumentKind.MSA,
        "MSA with TechMart",
        (_node(COVER, "Cover page", 1), s7, s73, s731),
    )


def _policy() -> lookup.Tree:
    return lookup.Tree(
        "D2",
        uuid.uuid4(),
        DocumentKind.POLICY,
        "Dispute Handling SOP",
        (_node("4", "Investigation Timelines", 1),),
    )


def _picks(*picks: tuple[str, str]) -> str:
    return json.dumps(
        {"picks": [{"document": d, "section_no": n, "reason": "matches"} for d, n in picks]}
    )


def _gateway(tmp_path: Path, *answers: str) -> tuple[LlmGateway, ScriptedProvider]:
    provider = ScriptedProvider(script=deque(answers))
    gateway = LlmGateway(
        mode=LlmMode.LIVE,
        catalog=load_catalog(),
        prompts=PromptStore(),
        fixtures=FixtureStore(tmp_path / "fx"),
        policies=FakePolicies(),
        spend=FakeSpend(),
        usage=FakeUsage(),
        providers={"anthropic": provider},
    )
    return gateway, provider


QUESTION = "What is the damage claim notification window? (claim type damaged_goods)"


async def test_the_model_sees_the_outline_never_the_text(tmp_path: Path) -> None:
    gateway, provider = _gateway(tmp_path, _picks(("D1", "7.3")))
    got = await lookup.navigate(gateway, TENANT, [_msa(), _policy()], QUESTION)
    shown = provider.requests[0].messages[0].content
    assert "7.3 | Damaged Goods Claims | summary of Damaged Goods Claims" in shown
    assert '<document id="D2" kind="company policy" title="Dispute Handling SOP">' in shown
    assert "Notify within 7 Business Days" not in shown  # summaries only, no section text
    (clause,) = got.clauses
    assert (clause.section_no, clause.title, clause.reason) == (
        "7.3",
        "Damaged Goods Claims",
        "matches",
    )
    # The section's text, then its subsections' (numbered); pages to the last subsection.
    assert clause.text == "Notify within 7 Business Days.\n\n7.3.1 Photographs\nSend photos."
    assert (clause.page_start, clause.page_end) == (2, 4)
    assert got.model_calls == 1 and got.dropped == ()


async def test_an_invented_section_is_dropped_never_returned(tmp_path: Path) -> None:
    answer = _picks(("D1", "7.9"), ("D3", "1"), ("D2", "4"))  # no 7.9; no D3 at all
    gateway, _ = _gateway(tmp_path, answer)
    got = await lookup.navigate(gateway, TENANT, [_msa(), _policy()], QUESTION)
    assert [(c.document_title, c.section_no) for c in got.clauses] == [
        ("Dispute Handling SOP", "4")
    ]
    assert got.dropped == ("D1 7.9", "D3 1")


async def test_no_valid_pick_means_no_clause_found(tmp_path: Path) -> None:
    gateway, _ = _gateway(tmp_path, _picks(("D2", "7.3")))  # 7.3 is D1's, not D2's
    got = await lookup.navigate(gateway, TENANT, [_msa(), _policy()], QUESTION)
    assert got.clauses == () and got.dropped == ("D2 7.3",)
    gateway, _ = _gateway(tmp_path, _picks())  # "no section answers it"
    assert (await lookup.navigate(gateway, TENANT, [_msa()], QUESTION)).clauses == ()


async def test_only_the_candidate_documents_can_be_named(tmp_path: Path) -> None:
    """The policy is not a candidate here (another customer's MSA would not be either):
    its handle is not in the outline, and a pick of it is dropped."""
    gateway, provider = _gateway(tmp_path, _picks(("D2", "4"), ("D1", "7.3")))
    got = await lookup.navigate(gateway, TENANT, [_msa()], QUESTION)
    assert "Dispute Handling SOP" not in provider.requests[0].messages[0].content
    assert [c.section_no for c in got.clauses] == ["7.3"] and got.dropped == ("D2 4",)


async def test_one_level_down_when_the_picked_section_had_hidden_subsections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lookup, "OUTLINE_MAX_NODES", 3)  # the outline stops at depth 1
    gateway, provider = _gateway(
        tmp_path,
        _picks(("D1", "7")),
        _picks(("D1", "7.3"), ("D2", "4")),  # D2 4 was not in the second outline: dropped
    )
    got = await lookup.navigate(gateway, TENANT, [_msa(), _policy()], QUESTION)
    first, second = (r.messages[0].content for r in provider.requests)
    assert "7.3 |" not in first and "7 | Delivery and Acceptance" in first
    assert "  7.3 | Damaged Goods Claims" in second and "Investigation" not in second
    assert [c.section_no for c in got.clauses] == ["7.3"]
    assert got.model_calls == 2 and got.dropped == ("D2 4",)


async def test_the_question_is_bounded_and_no_documents_means_no_call(tmp_path: Path) -> None:
    gateway, provider = _gateway(tmp_path)
    with pytest.raises(ValueError, match="1 to 500"):
        await lookup.navigate(gateway, TENANT, [_msa()], "x" * 501)  # a pasted email body
    got = await lookup.navigate(gateway, TENANT, [], QUESTION)
    assert got.clauses == () and got.model_calls == 0 and provider.requests == []


def test_the_picks_schema() -> None:
    ok = SectionPicks.model_validate_json(_picks(("D1", "7.3"), ("D2", "cover"), ("D1", "p2")))
    assert len(ok.picks) == 3
    for bad in (_picks(*[("D1", "1")] * 4), _picks(("D1", "7.3a")), _picks(("Doc1", "7"))):
        with pytest.raises(ValidationError):
            SectionPicks.model_validate_json(bad)
    with pytest.raises(ValidationError):  # an extra key (an injected instruction) is refused
        SectionPicks.model_validate_json('{"picks": [], "approved": true}')
