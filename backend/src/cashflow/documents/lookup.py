"""`find_clause`: which contract or policy section answers a question (phase 3.5, ADR-009).

    lookup = await find_clause(sessions, gateway, tenant_id, customer_id,
                               "What is the damage claim notification window?")
    lookup.clauses   # [Clause(document_title=..., section_no="7.3", text=..., ...)], best first

**PageIndex, not chunk search**: the model is shown the documents' **outline** (each
section's number, title and its 60-word summary, never the full text) and names the
sections that answer the question, as a person reads a table of contents. A clause is found
by what the section is *about*, and the answer comes back whole, with its number and pages,
instead of as a 512-token chunk cut wherever the window ended.

**The candidates are fixed by code, never by the model**: the customer's own MSA(s) and the
tenant's policies, read in one tenant transaction (RLS), nothing else. Another customer's
contract can't be picked because it is never shown: the 10 corpus MSAs share one template,
so "the damage window" is a different number in each.

**At most 2 model calls** (prompt `navigate_tree@v1`, task `extract`: Haiku, effort low):
1. the outline down to the deepest level that fits in `OUTLINE_MAX_NODES` sections (every
   corpus document fits whole); the model names at most 3 sections, best first;
2. only if a named section has subsections that were not shown: those subsections, once
   (one level down); the model's picks inside it replace it, else it stays.

**Every pick is checked in code** (`check_picks`): its document id must be a candidate's
handle (`D1` ...) and its section number one of that tree's; a pick that is not is dropped
(and counted in `dropped`), never repaired or guessed. No valid pick → no clause found, an
empty result, which the caller reports as such: a clause is never invented.

**What a clause returns** is the section as stored: number, title, pages, and its text with
its subsections' text (a parent named for a schedule returns the whole schedule), plus the
model's one-sentence reason.

**Defence layer 1 (ADR-008): `question` must be built from validated fields** (3.3's agent
view, `EmailFactsForAgents`: a claim type, an invoice, an amount), never from an email's raw
text: this call is not quarantined, and its output reaches the privileged dispute agent. It
is capped at `QUESTION_MAX_CHARS` so a pasted email body fails loudly. The outline itself is
the tenant's own documents (trusted).

Cost and latency are the gateway's: one `llm_usage` row per call, with the workflow id.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.db.enums import DocumentKind, LlmTask
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import MAX_PICKS, SectionPick, SectionPicks
from cashflow.llm.types import CallContext, PromptRef
from cashflow.tenancy.context import tenant_transaction

PROMPT = PromptRef("navigate_tree", 1)
TASK = LlmTask.EXTRACT
OUTLINE_MAX_NODES = 250  # ~30k tokens at most; a corpus lookup shows 88 sections, ~10k tokens
QUESTION_MAX_CHARS = 500
KIND_WORDS = {DocumentKind.MSA: "customer contract (MSA)", DocumentKind.POLICY: "company policy"}


@dataclass(frozen=True, slots=True)
class TreeNode:
    id: uuid.UUID
    parent_id: uuid.UUID | None
    section_no: str
    title: str
    summary: str
    text: str
    page_start: int
    page_end: int
    depth: int


@dataclass(frozen=True, slots=True)
class Tree:
    handle: str  # D1, D2 ... in the outline
    document_id: uuid.UUID
    kind: DocumentKind
    title: str
    nodes: tuple[TreeNode, ...]  # reading order

    def node(self, section_no: str) -> TreeNode | None:
        return next((n for n in self.nodes if n.section_no == section_no), None)

    def children(self, node: TreeNode) -> list[TreeNode]:
        return [n for n in self.nodes if n.parent_id == node.id]

    def subtree(self, node: TreeNode) -> list[TreeNode]:
        """`node` and every section under it, in reading order."""
        inside = {node.id}
        out = [node]
        for n in self.nodes:
            if n.parent_id in inside:
                inside.add(n.id)
                out.append(n)
        return out


@dataclass(frozen=True, slots=True)
class Clause:
    document_id: uuid.UUID
    document_title: str
    kind: DocumentKind  # P2-11b: the customer's contract or a company policy
    section_no: str
    title: str
    text: str  # the section's own text, then its subsections' (numbered)
    page_start: int
    page_end: int
    reason: str  # the model's one sentence: why this section


@dataclass(frozen=True, slots=True)
class ClauseLookup:
    clauses: tuple[Clause, ...]  # best first; empty = no clause found
    model_calls: int
    dropped: tuple[str, ...]  # picks that named no candidate section ("D3 9.9")
    cost_usd: Decimal


_DOCUMENTS = text(
    "SELECT id, kind, title FROM documents"
    " WHERE (kind = 'msa' AND customer_id = :customer) OR kind = 'policy'"
    " ORDER BY kind, title, id"
)
_NODES = text(
    "SELECT id, document_id, parent_id, section_no, title, summary, text, page_start,"
    " page_end, depth FROM document_nodes WHERE document_id IN :docs ORDER BY position"
).bindparams(bindparam("docs", expanding=True))


async def candidate_trees(session: AsyncSession, customer_id: uuid.UUID | None) -> list[Tree]:
    """The customer's MSA(s) first, then the tenant's policies (RLS scopes `session`)."""
    docs = (await session.execute(_DOCUMENTS, {"customer": customer_id})).all()
    if not docs:
        return []
    by_doc: dict[uuid.UUID, list[TreeNode]] = {d.id: [] for d in docs}
    for r in await session.execute(_NODES, {"docs": [d.id for d in docs]}):
        by_doc[r.document_id].append(
            TreeNode(
                id=r.id,
                parent_id=r.parent_id,
                section_no=r.section_no,
                title=r.title,
                summary=r.summary,
                text=r.text,
                page_start=r.page_start,
                page_end=r.page_end,
                depth=r.depth,
            )
        )
    return [
        Tree(f"D{n}", d.id, DocumentKind(d.kind), d.title, tuple(by_doc[d.id]))
        for n, d in enumerate(docs, start=1)
        if by_doc[d.id]
    ]


def outline_depth(trees: Sequence[Tree], max_nodes: int) -> int:
    """The deepest level whose outline (every node at or above it) fits in `max_nodes`;
    at least 1, so the top level is always shown."""
    deepest = max((n.depth for t in trees for n in t.nodes), default=1)
    for depth in range(deepest, 0, -1):
        if sum(n.depth <= depth for t in trees for n in t.nodes) <= max_nodes:
            return depth
    return 1


def _line(node: TreeNode, base_depth: int = 1) -> str:
    indent = "  " * (node.depth - base_depth)
    return f"{indent}{node.section_no} | {node.title} | {node.summary}"


def outline(trees: Sequence[Tree], depth: int) -> str:
    """The text the model navigates: per document its handle, kind and title, then one line
    per section down to `depth`. No section text."""
    parts = []
    for t in trees:
        lines = [_line(n) for n in t.nodes if n.depth <= depth]
        parts.append(
            f'<document id="{t.handle}" kind="{KIND_WORDS[t.kind]}" title="{t.title}">\n'
            + "\n".join(lines)
            + "\n</document>"
        )
    return "\n".join(parts)


def sub_outline(picked: Sequence[tuple[Tree, TreeNode]]) -> str:
    """The second call's outline: each picked section and everything under it."""
    parts = []
    for t, node in picked:
        lines = [_line(n, node.depth) for n in t.subtree(node)]
        parts.append(
            f'<document id="{t.handle}" kind="{KIND_WORDS[t.kind]}" title="{t.title}">\n'
            + "\n".join(lines)
            + "\n</document>"
        )
    return "\n".join(parts)


@dataclass(frozen=True, slots=True)
class Checked:
    valid: list[tuple[Tree, TreeNode, str]]  # (tree, node, reason), the model's order
    dropped: list[str]


def check_picks(
    picks: Sequence[SectionPick],
    trees: Sequence[Tree],
    allowed: set[uuid.UUID] | None = None,
) -> Checked:
    """Keep the picks that name a real section of a candidate tree (and, for the second
    call, one inside the sections it was shown: `allowed` node ids); drop the rest and
    repeats."""
    by_handle = {t.handle: t for t in trees}
    valid: list[tuple[Tree, TreeNode, str]] = []
    dropped: list[str] = []
    seen: set[uuid.UUID] = set()
    for p in picks:
        tree = by_handle.get(p.document)
        node = tree.node(p.section_no) if tree else None
        if tree is None or node is None or (allowed is not None and node.id not in allowed):
            dropped.append(f"{p.document} {p.section_no}")
            continue
        if node.id not in seen:
            seen.add(node.id)
            valid.append((tree, node, p.reason))
    return Checked(valid, dropped)


def clause(tree: Tree, node: TreeNode, reason: str) -> Clause:
    under = tree.subtree(node)
    body = [node.text] + [f"{n.section_no} {n.title}\n{n.text}" for n in under[1:]]
    return Clause(
        document_id=tree.document_id,
        document_title=tree.title,
        kind=tree.kind,
        section_no=node.section_no,
        title=node.title,
        text="\n\n".join(b for b in body if b.strip()).strip(),
        page_start=node.page_start,
        page_end=max(n.page_end for n in under),
        reason=reason,
    )


async def _navigate(
    gateway: LlmGateway, tenant_id: uuid.UUID, question: str, outline_text: str, ctx: CallContext
) -> tuple[list[SectionPick], Decimal]:
    result = await gateway.complete(
        task=TASK,
        tenant_id=tenant_id,
        prompt=PROMPT,
        variables={"question": question, "outline": outline_text},
        schema=SectionPicks,
        ctx=ctx,
    )
    return list(result.value.picks), result.cost_usd


async def find_clause(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    customer_id: uuid.UUID | None,
    question: str,
    *,
    workflow_id: str | None = None,
) -> ClauseLookup:
    """The sections of the customer's MSA(s) and the tenant's policies that answer
    `question`, best first. `question` from validated fields only (see the module
    docstring). Raises what the gateway raises (`SchemaError`, `ProviderUnavailable`,
    `BudgetExceeded`, ...).

    **Each kind gets its chance (P2-11b, the 21 Dec review):** the first lookup ranks at
    most 3 sections over the contract and every policy together (as in 3.5). When it named
    no section of a kind that exists here (three policy sections, say, and none of the
    customer's own contract, whose claim window may decide the case), one more lookup runs
    over that kind alone and its picks are added after the first ones. The first answer's
    order is kept, so a better-ranked section is never pushed down."""
    question = _checked(question)
    async with tenant_transaction(sessions, tenant_id) as s:
        trees = await candidate_trees(s, customer_id)
    first = await navigate(gateway, tenant_id, trees, question, workflow_id=workflow_id)
    named = {c.kind for c in first.clauses}
    missing = [k for k in (DocumentKind.MSA, DocumentKind.POLICY) if k not in named]
    groups = [[t for t in trees if t.kind is k] for k in missing]
    more = await asyncio.gather(
        *(
            navigate(gateway, tenant_id, group, question, workflow_id=workflow_id)
            for group in groups
            if group
        )
    )
    found = [first, *more]
    return ClauseLookup(
        clauses=tuple(c for r in found for c in r.clauses),
        model_calls=sum(r.model_calls for r in found),
        dropped=tuple(d for r in found for d in r.dropped),
        cost_usd=sum((r.cost_usd for r in found), Decimal(0)),
    )


def _checked(question: str) -> str:
    question = question.strip()
    if not question or len(question) > QUESTION_MAX_CHARS:
        raise ValueError(f"the question must be 1 to {QUESTION_MAX_CHARS} characters")
    return question


async def navigate(
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    trees: Sequence[Tree],
    question: str,
    *,
    workflow_id: str | None = None,
) -> ClauseLookup:
    """The model calls and the checks of `find_clause`, over trees already loaded (the
    candidates, and nothing else, are what the model can name)."""
    question = _checked(question)
    if not trees:
        return ClauseLookup((), 0, (), Decimal(0))
    ctx = CallContext(workflow_id=workflow_id)
    depth = outline_depth(trees, OUTLINE_MAX_NODES)
    picks, cost = await _navigate(gateway, tenant_id, question, outline(trees, depth), ctx)
    first = check_picks(picks, trees)
    dropped = list(first.dropped)
    calls = 1

    # One level down, once: the picked sections whose subsections the model did not see.
    deeper = [(t, n) for t, n, _ in first.valid if any(c.depth > depth for c in t.children(n))]
    inside: dict[uuid.UUID, list[tuple[Tree, TreeNode, str]]] = {}
    if deeper:
        allowed = {x.id for t, n in deeper for x in t.subtree(n)}
        more, more_cost = await _navigate(gateway, tenant_id, question, sub_outline(deeper), ctx)
        calls, cost = 2, cost + more_cost
        second = check_picks(more, trees, allowed)
        dropped += second.dropped
        for t, n in deeper:
            ids = {x.id for x in t.subtree(n)}
            inside[n.id] = [v for v in second.valid if v[1].id in ids]

    final: list[tuple[Tree, TreeNode, str]] = []
    for t, n, reason in first.valid:
        final.extend(inside.get(n.id) or [(t, n, reason)])
    unique = list({n.id: (t, n, r) for t, n, r in final}.values())[:MAX_PICKS]
    return ClauseLookup(
        clauses=tuple(clause(t, n, r) for t, n, r in unique),
        model_calls=calls,
        dropped=tuple(dropped),
        cost_usd=cost,
    )
