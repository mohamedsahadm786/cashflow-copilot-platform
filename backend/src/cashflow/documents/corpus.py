"""The demo tenant's contracts and policies: `corpus/msas/*.pdf` and `corpus/policies/*.pdf`.

    results = await index_corpus_documents(sessions, gateway, store, tenant_id)

**Which customer an MSA belongs to is read from the MSA itself**, not from its file name or
a hand-made list: the cover page names the parties, `... and\\n TechMart Electronics LLC\\n
("Buyer")`, and that name must be exactly one of the tenant's customers (`customers.name`,
which the ERP sync wrote from the same master data). No match, or two, is an error: an MSA
filed under the wrong customer would answer another customer's dispute.

Used by `make index-documents` and `make demo` (seed), and by the PageIndex eval.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.config import REPO_ROOT
from cashflow.db.enums import DocumentKind
from cashflow.documents.index import IndexResult, index_document
from cashflow.documents.parse import read_pdf
from cashflow.llm.gateway import LlmGateway
from cashflow.storage.objects import ObjectStore
from cashflow.tenancy.context import tenant_transaction

CORPUS = REPO_ROOT / "corpus"
FOLDERS = {"msas": DocumentKind.MSA, "policies": DocumentKind.POLICY}
_BUYER = re.compile(r"\band\s*\n\s*(?P<name>[^\n(]+?)\s*\n\s*\(\"Buyer\"\)")


@dataclass(frozen=True, slots=True)
class CorpusDocument:
    path: Path
    kind: DocumentKind


def corpus_documents(root: Path = CORPUS) -> list[CorpusDocument]:
    return [
        CorpusDocument(path, kind)
        for folder, kind in FOLDERS.items()
        for path in sorted((root / folder).glob("*.pdf"))
    ]


def buyer_name(data: bytes) -> str:
    """The Buyer party named on an MSA's cover page."""
    _, pages = read_pdf(data)
    m = _BUYER.search("\n".join(pages[0]) if pages else "")
    if m is None:
        raise ValueError("no Buyer party on the cover page")
    return " ".join(m.group("name").split())


async def customer_by_name(session: AsyncSession, name: str) -> uuid.UUID:
    rows = (
        await session.execute(text("SELECT id FROM customers WHERE name = :n"), {"n": name})
    ).all()
    if len(rows) != 1:
        raise ValueError(f"{len(rows)} customers are named {name!r}: expected exactly one")
    customer_id: uuid.UUID = rows[0].id
    return customer_id


async def index_corpus_documents(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    store: ObjectStore,
    tenant_id: uuid.UUID,
    root: Path = CORPUS,
) -> list[tuple[CorpusDocument, IndexResult]]:
    out = []
    for item in corpus_documents(root):
        data = item.path.read_bytes()
        customer_id = None
        if item.kind is DocumentKind.MSA:
            async with tenant_transaction(sessions, tenant_id) as s:
                customer_id = await customer_by_name(s, buyer_name(data))
        result = await index_document(
            sessions,
            gateway,
            store,
            tenant_id,
            data,
            kind=item.kind,
            customer_id=customer_id,
            fallback_title=item.path.stem,
        )
        out.append((item, result))
    return out
