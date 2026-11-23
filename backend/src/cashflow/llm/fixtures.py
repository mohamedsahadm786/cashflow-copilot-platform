"""Record/replay files: tests and CI get real model answers without calling a model.

    LLM_MODE=record  → call the provider, save the answer under its key   (by hand, costs $)
    LLM_MODE=replay  → read the saved answer; no file = FixtureMissing    (tests, CI)

The key is sha256 over exactly what decides the answer (section 13.2 step 6): the prompt
name and version, the variables, the schema and its version, the model class, and for a
repair, the rejected answer and the validation errors. Not the provider or model id, so a
model upgrade in `models.toml` re-records on purpose instead of breaking every test.

Files: `backend/tests/fixtures/llm/{prompt}/v{n}/{key}.json`, readable and diff-able in a
PR. Only synthetic corpus data is ever recorded (CLAUDE.md), so committing them is safe.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cashflow.llm.catalog import ModelClass
from cashflow.llm.prompts import canonical_json
from cashflow.llm.types import FixtureMissing, PromptRef, Usage

FIXTURE_FORMAT = 1


@dataclass(frozen=True, slots=True)
class FixtureKey:
    prompt: PromptRef
    parts: dict[str, Any]
    digest: str


@dataclass(frozen=True, slots=True)
class Recording:
    text: str
    provider: str
    model: str
    usage: Usage
    # The provider call's wall time when it was recorded (2.6); None in older recordings.
    latency_ms: int | None = None


def fixture_key(
    *,
    prompt: PromptRef,
    variables: dict[str, Any],
    schema_name: str,
    schema_version: int,
    model_class: ModelClass,
    repair_of: tuple[str, str, int] | None = None,
) -> FixtureKey:
    """`repair_of` = (the rejected answer, the validation errors, the repair text version)."""
    parts: dict[str, Any] = {
        "prompt": prompt.name,
        "prompt_version": prompt.version,
        "variables": variables,
        "schema": schema_name,
        "schema_version": schema_version,
        "model_class": model_class.value,
    }
    if repair_of is not None:
        answer, errors, version = repair_of
        parts["repair_of"] = {"answer": answer, "errors": errors, "instruction": version}
    digest = hashlib.sha256(canonical_json(parts).encode()).hexdigest()
    return FixtureKey(prompt=prompt, parts=parts, digest=digest)


class FixtureStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def path(self, key: FixtureKey) -> Path:
        return self._root / key.prompt.name / f"v{key.prompt.version}" / f"{key.digest}.json"

    def load(self, key: FixtureKey) -> Recording:
        path = self.path(key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise FixtureMissing(
                f"no recording for {key.prompt} (key {key.digest[:12]}…) at {path}. "
                "Record it on purpose with LLM_MODE=record"
            ) from None
        return Recording(
            text=data["answer"]["text"],
            provider=data["answer"]["provider"],
            model=data["answer"]["model"],
            usage=Usage(**data["answer"]["usage"]),
            latency_ms=data["answer"].get("latency_ms"),
        )

    def save(self, key: FixtureKey, recording: Recording, now: dt.datetime) -> Path:
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        answer: dict[str, Any] = {
            "provider": recording.provider,
            "model": recording.model,
            "usage": {
                "input_tokens": recording.usage.input_tokens,
                "output_tokens": recording.usage.output_tokens,
                "cache_read_tokens": recording.usage.cache_read_tokens,
                "cache_write_tokens": recording.usage.cache_write_tokens,
            },
            "text": recording.text,
        }
        if recording.latency_ms is not None:
            answer["latency_ms"] = recording.latency_ms
        body = {
            "format": FIXTURE_FORMAT,
            "key": key.digest,
            "recorded_at": now.isoformat(),
            "request": key.parts,
            "answer": answer,
        }
        # Write then rename: a crash mid-write never leaves half a fixture behind.
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(body, indent=2, ensure_ascii=False, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)
        return path
