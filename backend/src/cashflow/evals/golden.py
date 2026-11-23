"""The golden-set format for new suites (phase 2.6): JSON Lines, one case per line.

    {"id": "dispute-0007", "input": {...}, "expected": {...}, "tags": ["arabic"],
     "source": "corpus", "added_in": "3.2", "note": "the customer quotes MSA §7.3"}

- `id` is unique and never reused: a case's history (which run got it right) follows it.
- `source` keeps hand-labelled corpus, generated (synthetic) and labelled production cases
  apart (`report.SOURCES`).
- `expected` is whatever the suite scores against; `input` is what the system under test sees.

The cash suites (1.8 to 2.4) predate this format and keep their own files (`golden.json`,
`synthetic_hard.json`); their suites report the same `cases` counts. `make check` validates
every `evals/**/*.jsonl`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class GoldenCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    input: dict[str, Any]
    expected: Any
    tags: list[str] = Field(default_factory=list)
    source: Literal["corpus", "synthetic", "production"]
    added_in: str = Field(pattern=r"^\d+\.\d+[a-z]?$")  # the phase, e.g. "3.2"
    note: str | None = None


def load(path: Path) -> list[GoldenCase]:
    """Every case in `path`, or a ValueError naming each bad line (all of them, not the first)."""
    cases: list[GoldenCase] = []
    errors: list[str] = []
    seen: set[str] = set()
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            case = GoldenCase.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValidationError) as exc:
            errors.append(f"{path.name}:{number}: {exc}".splitlines()[0])
            continue
        if case.id in seen:
            errors.append(f"{path.name}:{number}: duplicate id {case.id}")
        seen.add(case.id)
        cases.append(case)
    if errors:
        raise ValueError("\n".join(errors))
    return cases


def counts(cases: list[GoldenCase]) -> dict[str, int]:
    out = {"corpus": 0, "synthetic": 0, "production": 0}
    for case in cases:
        out[case.source] += 1
    return out
