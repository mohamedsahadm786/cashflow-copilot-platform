"""The retrieval eval's cases and documents (phase 3.4), shared by the eval and the model
comparison.

**In scope for 3.4** are the `corpus/eval_data/rag_eval_set.json` items whose expected chunks
are all past disputes (`D-001` ...) or emails: hybrid search covers those two kinds. The other
modes wait for their phases: `pageindex` (MSA and policy clauses, 3.5) and `graphrag`
(customer groups, later). Which items that leaves is computed, not listed by hand, so a new
corpus item joins the eval on its own.

**Arabic** (`queries_ar.json`): the corpus set has no Arabic query. Each Arabic item is a
translation of one in-scope English item and takes that item's expected chunks from the
corpus file, so the two can't drift apart.

**The documents** are the 25 past disputes (`corpus/disputes/disputes.json`), as
`cashflow.search.documents.dispute_document` writes them: the text production embeds.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT
from cashflow.db.enums import DisputeClaimType, DisputeOutcome
from cashflow.search.documents import dispute_document

HERE = Path(__file__).resolve().parent
RAG_SET = REPO_ROOT / "corpus" / "eval_data" / "rag_eval_set.json"
DISPUTES = REPO_ROOT / "corpus" / "disputes" / "disputes.json"
ARABIC = HERE / "queries_ar.json"
DISPUTE_REF = re.compile(r"^D-\d{3}$")
EMAIL_REF = re.compile(r"^email:\d+$")
K = 5


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    query: str
    expected: frozenset[str]  # dispute refs (D-001) or email refs (email:12)
    arabic: bool
    mode: str  # the corpus item's retrieval_mode


def _in_scope(chunks: list[str]) -> bool:
    return bool(chunks) and all(DISPUTE_REF.match(c) or EMAIL_REF.match(c) for c in chunks)


def load_cases() -> tuple[list[Case], dict[str, Any]]:
    """The in-scope cases (English, then Arabic) and what was left out, by mode."""
    items = json.loads(RAG_SET.read_text(encoding="utf-8"))
    kept = [i for i in items if _in_scope(i["expected_chunks"])]
    english = [
        Case(i["id"], i["query"], frozenset(i["expected_chunks"]), False, i["retrieval_mode"])
        for i in kept
    ]
    by_id = {c.id: c for c in english}
    arabic = [
        Case(a["id"], a["query"], by_id[a["translates"]].expected, True, "vector")
        for a in json.loads(ARABIC.read_text(encoding="utf-8"))["items"]
    ]
    scope = {
        "corpus_items": len(items),
        "in_scope": len(english),
        "in_scope_by_mode": dict(Counter(c.mode for c in english)),
        "left_out_by_mode": dict(Counter(i["retrieval_mode"] for i in items if i not in kept)),
        "arabic": len(arabic),
    }
    return english + arabic, scope


def corpus_disputes() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(DISPUTES.read_text(encoding="utf-8"))
    return rows


def dispute_text(row: dict[str, Any]) -> str:
    return dispute_document(
        customer_name=row["customer_name"],
        claim_type=DisputeClaimType(row["dispute_type"]),
        outcome=DisputeOutcome(row["resolution_type"]),
        notes=row["resolution_notes"],
    )


def score(ranked: dict[str, list[str]], cases: list[Case]) -> dict[str, Any]:
    """recall@5 (the share of a case's expected chunks in its top 5, averaged), hit@5 (at
    least one in the top 5), MRR (1 / the rank of the first expected chunk, 0 if none in
    the list); overall, English, Arabic."""

    def group(subset: list[Case]) -> dict[str, Any]:
        if not subset:
            return {"cases": 0}
        recall = hits = rr = 0.0
        for c in subset:
            top = ranked[c.id]
            recall += len(c.expected & set(top[:K])) / len(c.expected)
            hits += bool(c.expected & set(top[:K]))
            first = next((n for n, ref in enumerate(top, 1) if ref in c.expected), None)
            rr += 1 / first if first else 0.0
        n = len(subset)
        return {
            "cases": n,
            "recall_at_5": round(recall / n, 4),
            "hit_at_5": round(hits / n, 4),
            "mrr": round(rr / n, 4),
        }

    return {
        "all": group(cases),
        "english": group([c for c in cases if not c.arabic]),
        "arabic": group([c for c in cases if c.arabic]),
    }
