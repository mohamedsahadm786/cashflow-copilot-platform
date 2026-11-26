"""One summary of at most 60 words per section, written once (phase 3.5).

    plan = summary_plan(inputs, cached)            # which inputs need a model call
    summaries = await summarize(gateway, tenant_id, plan.missing)

**The call**: prompt `summarize_section@v1`, task `extract` (Haiku, effort low), answer
`SectionSummary` (<= 60 words, checked by the schema, so a longer one gets the gateway's one
repair). **Not quarantined**: the documents are the tenant's own contracts and policies
(trusted, like its ERP data), not text from outside. The input is the section's kind, number,
title, own text (the first 12,000 characters: a cost cap far above any corpus section) and
its subsections' numbers and titles, so a parent with no text of its own is summarized by
what it contains. Not the document's title: the same clause text in two customers' MSAs is
the same input, so it is summarized once.

**The cache key** is `summary_key` = the SHA-256 of that exact input (canonical JSON) with
the prompt version (`summary_prompt`): an unchanged section is never summarized again, by a
re-index, a parser bump or another document with the same clause; a changed text, title or
subsection list, or a new prompt version, is. The key lives on `document_nodes`, so the
cache is the tenant's own (RLS), never shared across tenants.

**An answer still invalid after the gateway's one repair** (more than 60 words twice) gets
an extractive summary: the title and the section's first 60 words, `summary_prompt =
extractive`. It is never a cache hit, so the next indexing run asks the model again.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from cashflow.db.enums import DocumentKind, LlmTask
from cashflow.documents.parse import ParsedDocument, ParsedNode
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.prompts import canonical_json
from cashflow.llm.schemas import MAX_SUMMARY_WORDS, SectionSummary
from cashflow.llm.types import CallContext, PromptRef, SchemaError

PROMPT = PromptRef("summarize_section", 1)
TASK = LlmTask.EXTRACT
MAX_TEXT_CHARS = 12_000
CONCURRENCY = 4  # model calls at once (= LLM_CONCURRENCY of the agents worker)
EXTRACTIVE = "extractive"  # `summary_prompt` of a fallback summary (never a cache hit)
KIND_WORDS = {DocumentKind.MSA: "customer contract (MSA)", DocumentKind.POLICY: "company policy"}


@dataclass(frozen=True, slots=True)
class SummaryInput:
    variables: dict[str, str]

    @property
    def key(self) -> str:
        return hashlib.sha256(canonical_json(self.variables).encode("utf-8")).hexdigest()


def summary_input(kind: DocumentKind, doc: ParsedDocument, node: ParsedNode) -> SummaryInput:
    children = [doc.nodes[i] for i in node.children]
    return SummaryInput(
        {
            "kind": KIND_WORDS[kind],
            "section_no": node.section_no,
            "title": node.title,
            "subsections": "\n".join(f"{c.section_no} {c.title}" for c in children) or "(none)",
            "text": node.text[:MAX_TEXT_CHARS] or "(no text of its own)",
        }
    )


@dataclass(frozen=True, slots=True)
class SummaryPlan:
    missing: list[SummaryInput]  # distinct inputs to send to the model
    cached: int  # nodes whose summary comes from the cache


def summary_plan(inputs: Sequence[SummaryInput], cached: Mapping[str, str]) -> SummaryPlan:
    """The cache rule without a database: `cached` = summary key → a stored summary of
    exactly that input under this prompt version (any document of the tenant)."""
    missing = list({i.key: i for i in inputs if i.key not in cached}.values())
    return SummaryPlan(missing=missing, cached=sum(i.key in cached for i in inputs))


@dataclass(frozen=True, slots=True)
class Summary:
    text: str
    source: str  # `summarize_section@v1`, or `extractive` (cut from the section's own words)


def extractive_summary(item: SummaryInput) -> Summary:
    """The fallback when the model's answer is still invalid after the gateway's one repair
    (e.g. more than 60 words twice): the section's title and the first words of its text,
    cut at 60 words. Nothing invented, nothing
    blocked: the tree is still built, and the source says it is not a model's summary."""
    v = item.variables
    words = f"{v['title']}: {v['text']}".split()
    if len(words) <= MAX_SUMMARY_WORDS:
        return Summary(" ".join(words), EXTRACTIVE)
    return Summary(" ".join(words[:MAX_SUMMARY_WORDS]) + " ...", EXTRACTIVE)


async def summarize(
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    inputs: Sequence[SummaryInput],
    *,
    workflow_id: str | None = None,
) -> dict[str, Summary]:
    """Summary key → summary, one gateway call per input (at most `CONCURRENCY` at once).
    An answer still invalid after the repair (`SchemaError`) → `extractive_summary`; every
    other gateway error (outage, budget) is raised: nothing is half-written, the caller
    writes afterwards, and a re-run asks again."""
    limit = asyncio.Semaphore(CONCURRENCY)
    ctx = CallContext(workflow_id=workflow_id)

    async def one(item: SummaryInput) -> tuple[str, Summary]:
        async with limit:
            try:
                result = await gateway.complete(
                    task=TASK,
                    tenant_id=tenant_id,
                    prompt=PROMPT,
                    variables=item.variables,
                    schema=SectionSummary,
                    ctx=ctx,
                )
            except SchemaError:
                return item.key, extractive_summary(item)
        return item.key, Summary(result.value.summary, str(PROMPT))

    return dict(await asyncio.gather(*(one(i) for i in inputs)))
