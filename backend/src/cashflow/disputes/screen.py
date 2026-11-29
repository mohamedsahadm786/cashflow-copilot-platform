"""What the dispute screen shows about each piece of evidence (phase 3.9).

    cards = await clause_cards(session, evidence_rows)   # {evidence row id: ClauseCard}
    fields = structured_fields(row)                       # the tool's fields, or None

The recommendation's claims cite evidence by handle (`E1`); the screen turns each handle into
a card a person can check against the source:

- **clause**: the document's title, the section number and title, its page range, and the
  text the agent was shown (`dispute_evidence.excerpt`, the contract's own words: a trusted
  tenant document, never an email). The section title and pages are read from the PageIndex
  tree (`document_nodes`) by the evidence's document id and section number (`ref` is
  "<title> §<section>"). A tree rebuilt since keeps its section numbers; a section that is
  gone leaves the card with the excerpt only, never a guess.
- **similar case, invoice fact, e-invoice status, group exposure**: the structured fields
  the tool stored (JSON in `excerpt`, `cashflow.disputes.tools`): our own records only.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.enums import EvidenceKind
from cashflow.db.models.documents import Document, DocumentNode
from cashflow.db.models.search import DisputeEvidence

SECTION_MARK = " §"


@dataclass(frozen=True, slots=True)
class ClauseCard:
    document_id: uuid.UUID | None
    document_title: str
    section_no: str
    section_title: str | None
    page_start: int | None
    page_end: int | None
    text: str


def split_clause_ref(ref: str) -> tuple[str, str] | None:
    """`"MSA — Al Noor Medical Supplies §7.3"` → (title, "7.3"); None if not a clause ref."""
    if SECTION_MARK not in ref:
        return None
    title, section = ref.rsplit(SECTION_MARK, 1)
    section = section.strip()
    return (title.strip(), section) if title.strip() and section else None


def structured_fields(e: DisputeEvidence) -> dict[str, Any] | None:
    """The tool's structured fields (every kind but a clause, whose excerpt is text)."""
    if e.kind is EvidenceKind.CLAUSE:
        return None
    try:
        value = json.loads(e.excerpt)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


async def clause_cards(
    session: AsyncSession, evidence: Sequence[DisputeEvidence]
) -> dict[uuid.UUID, ClauseCard]:
    """One card per clause evidence row (RLS scopes the read to the caller's tenant)."""
    wanted: list[tuple[DisputeEvidence, str, str]] = []
    for e in evidence:
        if e.kind is not EvidenceKind.CLAUSE:
            continue
        split = split_clause_ref(e.ref)
        if split is not None:
            wanted.append((e, split[0], split[1]))
    if not wanted:
        return {}
    keys = [(e.ref_id, section) for e, _, section in wanted if e.ref_id is not None]
    nodes: dict[tuple[uuid.UUID, str], tuple[str, DocumentNode]] = {}
    if keys:
        rows = await session.execute(
            select(Document.title, DocumentNode)
            .join(Document, Document.id == DocumentNode.document_id)
            .where(
                or_(
                    *(
                        and_(DocumentNode.document_id == doc, DocumentNode.section_no == no)
                        for doc, no in keys
                    )
                )
            )
        )
        for doc_title, row in rows.tuples():
            nodes[(row.document_id, row.section_no)] = (doc_title, row)
    cards: dict[uuid.UUID, ClauseCard] = {}
    for e, title, section in wanted:
        found = nodes.get((e.ref_id, section)) if e.ref_id is not None else None
        node = found[1] if found is not None else None
        cards[e.id] = ClauseCard(
            document_id=e.ref_id,
            document_title=found[0] if found is not None else title,
            section_no=section,
            section_title=node.title if node is not None else None,
            page_start=node.page_start if node is not None else None,
            page_end=node.page_end if node is not None else None,
            text=e.excerpt,
        )
    return cards
