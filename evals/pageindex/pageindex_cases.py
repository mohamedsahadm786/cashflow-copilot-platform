"""The PageIndex eval's cases and scoring (phase 3.5).

**The cases** are the `corpus/eval_data/rag_eval_set.json` items with `retrieval_mode =
pageindex` (computed, not listed: 12 today), and `queries_ar.json`, one Arabic translation of
each (written before any model run; counted as synthetic). An item's expected chunk names a
file and a section: `msa_01_techmart.pdf §7.3`, `policy_collections.pdf §6`, `msa_04_
dubaifashion.pdf cover`.

**The customer of a case** is the one the question names, as a dispute would name it: the
customer whose name (or alias, `master_data.json`) has the longest leading run of words
(at least 6 characters) in the question, `TechMart's` → TechMart Electronics LLC. A question
that names no customer (the policy questions) is asked from a dispute of a customer chosen
in turn (the master data's order, one per such question), so the candidate documents always
hold one MSA as a distractor, as in production, where `find_clause` is always called for a
dispute's customer.

**Scoring**, per case, from the lookup's sections in order:
- **top-1 / top-3**: the expected section is the first / among the first 3 returned (same
  file, same section number exactly). The primary numbers;
- **within top-3**: a returned section is the expected one or one of its subsections
  (`4.2` inside `4`). Reported beside, never instead: a subsection may hold only part of
  the expected section's answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cashflow.config import REPO_ROOT

HERE = Path(__file__).resolve().parent
RAG_SET = REPO_ROOT / "corpus" / "eval_data" / "rag_eval_set.json"
MASTER = REPO_ROOT / "corpus" / "master_data.json"
ARABIC = HERE / "queries_ar.json"
MODE = "pageindex"
_CHUNK = re.compile(r"^(?P<file>[\w.-]+\.pdf)\s+(?:§(?P<no>\d+(?:\.\d+)*)|(?P<cover>cover))$")
MIN_NAME_CHARS = 6
TOP = 3


@dataclass(frozen=True, slots=True)
class Expected:
    file: str
    section_no: str

    def matches(self, file: str, section_no: str) -> bool:
        return file == self.file and section_no == self.section_no

    def contains(self, file: str, section_no: str) -> bool:
        return file == self.file and (
            section_no == self.section_no or section_no.startswith(self.section_no + ".")
        )


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    query: str
    expected: Expected
    customer: str | None  # the master data name of the case's customer
    customer_named: bool  # True: the question names it; False: assigned in turn
    arabic: bool


def parse_chunk(chunk: str) -> Expected:
    m = _CHUNK.match(chunk.strip())
    if m is None:
        raise ValueError(f"unreadable expected chunk {chunk!r}")
    return Expected(m.group("file"), m.group("no") or "cover")


def _names(customer: dict[str, Any]) -> list[str]:
    return [customer["name"], *customer.get("aliases", [])]


def named_customer(query: str, customers: list[dict[str, Any]]) -> str | None:
    """The customer whose name (or an alias) has the longest leading run of words in the
    query, if that run has at least `MIN_NAME_CHARS` characters; None if there is none or
    two customers tie."""
    lowered = query.lower()
    best: dict[str, int] = {}
    for c in customers:
        for name in _names(c):
            words = name.split()
            for n in range(len(words), 0, -1):
                run = " ".join(words[:n])
                if len(run) >= MIN_NAME_CHARS and run.lower() in lowered:
                    best[c["name"]] = max(best.get(c["name"], 0), len(run))
                    break
    if not best:
        return None
    top = max(best.values())
    winners = [name for name, length in best.items() if length == top]
    return winners[0] if len(winners) == 1 else None


def master_customers() -> list[dict[str, Any]]:
    master: dict[str, Any] = json.loads(MASTER.read_text(encoding="utf-8"))
    customers: list[dict[str, Any]] = sorted(master["customers"], key=lambda c: c["erp_id"])
    return customers


def load_cases() -> tuple[list[Case], dict[str, Any]]:
    """English cases, then their Arabic translations (same expected section, same customer)."""
    items = json.loads(RAG_SET.read_text(encoding="utf-8"))
    customers = master_customers()
    kept = [i for i in items if i["retrieval_mode"] == MODE]
    english: list[Case] = []
    turn = 0
    for i in kept:
        (chunk,) = i["expected_chunks"]  # one section per pageindex item
        named = named_customer(i["query"], customers)
        customer = named
        if customer is None:
            customer = customers[turn % len(customers)]["name"]
            turn += 1
        english.append(
            Case(i["id"], i["query"], parse_chunk(chunk), customer, named is not None, False)
        )
    by_id = {c.id: c for c in english}
    arabic = []
    for a in json.loads(ARABIC.read_text(encoding="utf-8"))["items"]:
        source = by_id[a["translates"]]
        arabic.append(
            Case(a["id"], a["query"], source.expected, source.customer, source.customer_named, True)
        )
    scope = {
        "corpus_items": len(items),
        "pageindex_items": len(english),
        "arabic": len(arabic),
        "customer_named": sum(c.customer_named for c in english),
    }
    return english + arabic, scope


def score(ranked: dict[str, list[tuple[str, str]]], cases: list[Case]) -> dict[str, Any]:
    """top-1, top-3 and within-top-3 counts and rates, overall / English / Arabic."""

    def group(subset: list[Case]) -> dict[str, Any]:
        n = len(subset)
        top1 = [c.id for c in subset if ranked[c.id][:1] and c.expected.matches(*ranked[c.id][0])]
        top3 = [c.id for c in subset if any(c.expected.matches(*r) for r in ranked[c.id][:TOP])]
        within = [c.id for c in subset if any(c.expected.contains(*r) for r in ranked[c.id][:TOP])]
        return {
            "cases": n,
            "top1": len(top1),
            "top3": len(top3),
            "within_top3": len(within),
            "top1_rate": round(len(top1) / n, 4) if n else None,
            "top3_rate": round(len(top3) / n, 4) if n else None,
            "none_found": sum(not ranked[c.id] for c in subset),
            "top3_missed": [c.id for c in subset if c.id not in top3],
        }

    return {
        "all": group(cases),
        "english": group([c for c in cases if not c.arabic]),
        "arabic": group([c for c in cases if c.arabic]),
    }
