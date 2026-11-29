"""Record/replay files: tests and CI get real model answers without calling a model.

    LLM_MODE=record  → call the provider, save the answer under its key   (by hand, costs $)
    LLM_MODE=replay  → read the saved answer; no file = FixtureMissing    (tests, CI)

The key is sha256 over exactly what decides the answer (section 13.2 step 6): the prompt
name and version, the variables, the schema and its version, the model class, and for a
repair, the rejected answer and the validation errors. Not the provider or model id, so a
model upgrade in `models.toml` re-records on purpose instead of breaking every test.

Files: `backend/tests/fixtures/llm/{prompt}/v{n}/{key}.json`, readable and diff-able in a
PR. Only synthetic corpus data is ever recorded (CLAUDE.md), so committing them is safe.

**Embeddings (3.4)** are recorded the same way, one file per text:
`backend/tests/fixtures/llm/embed/{model}/{key}.json`. Their key **does** include the model id
and revision (unlike a chat answer): a vector only means something next to the other vectors
of the same model, and the stored `embeddings.model` must name the model that made it. The
vector is kept as base64 of little-endian float32 (exactly what pgvector stores, ~5.5 KB for
1,024 dimensions); the text itself is not repeated, only its sha256 and length.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cashflow.llm.catalog import ModelClass
from cashflow.llm.prompts import canonical_json
from cashflow.llm.types import FixtureMissing, PromptRef, Usage

FIXTURE_FORMAT = 1
EMBED_FIXTURE_FORMAT = 1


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
    # 3.8: the model declined this request (a safety refusal): `text` is empty and replay
    # raises the same `ProviderError` (non-retryable), so CI sees what production saw.
    refusal: str | None = None


def fixture_key(
    *,
    prompt: PromptRef,
    variables: dict[str, Any],
    schema_name: str,
    schema_version: int,
    model_class: ModelClass,
    repair_of: tuple[str, str, int] | None = None,
    turn: dict[str, Any] | None = None,
) -> FixtureKey:
    """`repair_of` = (the rejected answer, the validation errors, the repair text version).
    `turn` (3.6, a tool-use turn): the tool definitions and the transcript so far, in the
    gateway's normalised form (`gateway.turn_key_parts`)."""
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
    if turn is not None:
        parts["turn"] = turn
    digest = hashlib.sha256(canonical_json(parts).encode()).hexdigest()
    return FixtureKey(prompt=prompt, parts=parts, digest=digest)


class FixtureStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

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
            refusal=data["answer"].get("refusal"),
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
        if recording.refusal is not None:
            answer["refusal"] = recording.refusal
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


# ---------------------------------------------------------------- embeddings (3.4)
@dataclass(frozen=True, slots=True)
class EmbedKey:
    model: str
    parts: dict[str, Any]  # what decides the vector, without the text (its sha256 instead)
    digest: str


@dataclass(frozen=True, slots=True)
class VectorRecording:
    vector: list[float]
    provider: str
    model: str
    input_tokens: int
    latency_ms: int | None = None  # this text's share of its batch's wall time


def embed_key(
    *, model: str, revision: str, max_seq_length: int, kind: str, prompt: str, text: str
) -> EmbedKey:
    """sha256 over the model, its revision and input length, the kind (query/document),
    the prefix and the text: everything that decides the vector, nothing else."""
    parts: dict[str, Any] = {
        "task": "embed",
        "model": model,
        "revision": revision,
        "max_seq_length": max_seq_length,
        "kind": kind,
        "prompt": prompt,
    }
    digest = hashlib.sha256(canonical_json(parts | {"text": text}).encode()).hexdigest()
    described = parts | {
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "text_chars": len(text),
    }
    return EmbedKey(model=model, parts=described, digest=digest)


def encode_vector(vector: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def decode_vector(data: str) -> list[float]:
    raw = base64.b64decode(data)
    return list(struct.unpack(f"<{len(raw) // 4}f", raw))


def _model_dir(model: str) -> str:
    """`BAAI/bge-m3` → `BAAI--bge-m3` (Hugging Face's own cache spelling)."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", model.replace("/", "--"))


class VectorStore:
    """Recorded vectors, next to the chat recordings (`FixtureStore`'s root)."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def path(self, key: EmbedKey) -> Path:
        return self._root / "embed" / _model_dir(key.model) / f"{key.digest}.json"

    def load(self, key: EmbedKey) -> VectorRecording:
        path = self.path(key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise FixtureMissing(
                f"no recorded vector for {key.parts['kind']} text "
                f"{key.parts['text_sha256'][:12]}… ({key.model}) at {path}. "
                "Record it on purpose: evals/retrieval/run_retrieval.py --mode record"
            ) from None
        answer = data["answer"]
        return VectorRecording(
            vector=decode_vector(answer["vector_f32_b64"]),
            provider=answer["provider"],
            model=answer["model"],
            input_tokens=answer["input_tokens"],
            latency_ms=answer.get("latency_ms"),
        )

    def save(self, key: EmbedKey, recording: VectorRecording, now: dt.datetime) -> Path:
        path = self.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            "format": EMBED_FIXTURE_FORMAT,
            "key": key.digest,
            "recorded_at": now.isoformat(),
            "request": key.parts,
            "answer": {
                "provider": recording.provider,
                "model": recording.model,
                "dim": len(recording.vector),
                "input_tokens": recording.input_tokens,
                "latency_ms": recording.latency_ms,
                "vector_f32_b64": encode_vector(recording.vector),
            },
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(body, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",  # the same bytes on Windows and in CI
        )
        os.replace(tmp, path)
        return path
