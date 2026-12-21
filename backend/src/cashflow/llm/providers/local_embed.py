"""The local embedding model: sentence-transformers on CPU torch, inside this process (3.4).

    embedder = LocalEmbedder()            # nothing loaded yet: importing this needs no torch
    await embedder.embed(texts, model="BAAI/bge-m3", revision="5617a9f…", ...)

**Why local:** the text never leaves the machine the worker runs on, so the residency rule
holds in every tier with no per-tier list (a `uae_selfhosted` worker runs in the UAE), it
costs $0 per call, and a corpus-sized index (thousands of texts) embeds in minutes on CPU.

**Why lazy:** torch and the model (1-2.5 GB of RAM) load on the first `embed`, not at
import. The API, the unit tests, CI and every replay never import `sentence_transformers`:
they use recorded vectors (`cashflow.llm.fixtures`). Installed only with `uv sync --group
embed` (the worker-agents process and the record tool).

**float32, always.** transformers 5 loads a model in the dtype its files were saved in;
Qwen3-Embedding's are bfloat16, and on a CPU without AVX-512 BF16 (the laptop's Ryzen 5600H)
that ran ~6 s per dispute text in the 3.4 comparison. Every model here runs in float32.

**Why a thread and a lock:** a forward pass is CPU-bound for seconds; in a thread it doesn't
stall the worker's event loop (Temporal heartbeats, other activities), and the lock keeps
one pass at a time, since torch already uses every core for one.

Pinned by `revision` (a Hugging Face commit): the same text gives the same vector on every
machine, which the recordings and the stored `embeddings` rely on.

**Remote code is off.** A model whose architecture lives in its repository's Python files
(`trust_remote_code`) runs code downloaded from the hub inside the worker. The app never
allows it; only the model-comparison tool may, for a named model at a pinned code commit
(`remote_code`), to *measure* such a candidate.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from cashflow.llm.providers import EmbedResponse
from cashflow.llm.types import ProviderError

log = logging.getLogger(__name__)

NAME = "local"


class LocalEmbedder:
    name = NAME

    def __init__(
        self, cache_dir: str | None = None, remote_code: Mapping[str, str] | None = None
    ) -> None:
        """`remote_code`: model id → the pinned commit of the code it needs (comparison
        tool only; empty in the app)."""
        self._cache_dir = cache_dir
        self._remote_code = dict(remote_code or {})
        self._models: dict[tuple[str, str, int], Any] = {}
        self._lock = asyncio.Lock()

    def _load(self, model: str, revision: str, max_seq_length: int) -> Any:
        key = (model, revision, max_seq_length)
        if key not in self._models:
            try:
                import torch
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:  # pragma: no cover - needs the embed group missing
                raise ProviderError(
                    NAME,
                    "sentence-transformers is not installed: `uv sync --group embed`",
                    retryable=False,
                ) from exc
            log.info("loading embedding model", extra={"model": model, "revision": revision})
            model_kwargs: dict[str, Any] = {"dtype": torch.float32}
            extra: dict[str, Any] = {}
            if model in self._remote_code:
                pinned = {"code_revision": self._remote_code[model]}
                model_kwargs |= pinned
                extra = {"trust_remote_code": True, "config_kwargs": pinned}
            st = SentenceTransformer(
                model,
                revision=revision,
                device="cpu",
                cache_folder=self._cache_dir,
                model_kwargs=model_kwargs,
                **extra,
            )
            st.max_seq_length = max_seq_length
            self._models[key] = st
        return self._models[key]

    def _run(
        self,
        texts: Sequence[str],
        model: str,
        revision: str,
        max_seq_length: int,
        batch_size: int,
        prompt: str,
    ) -> EmbedResponse:
        st = self._load(model, revision, max_seq_length)
        inputs = [prompt + t for t in texts]
        vectors = st.encode(
            inputs,
            batch_size=batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        tokens = st.tokenizer(inputs, truncation=True, max_length=max_seq_length)["input_ids"]
        return EmbedResponse(
            vectors=[[float(x) for x in v] for v in vectors],
            input_tokens=sum(len(t) for t in tokens),
        )

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        revision: str,
        max_seq_length: int,
        batch_size: int,
        prompt: str,
    ) -> EmbedResponse:
        async with self._lock:
            try:
                return await asyncio.to_thread(
                    self._run, texts, model, revision, max_seq_length, batch_size, prompt
                )
            except ProviderError:
                raise
            except MemoryError as exc:
                raise ProviderError(NAME, "out of memory while embedding", retryable=True) from exc
            except OSError as exc:  # the model files: not downloaded, no network for it
                raise ProviderError(NAME, f"model files: {exc}", retryable=True) from exc

    async def warm(self, *, model: str, revision: str, max_seq_length: int) -> None:
        """Load the model now (P2-12b): the first embedding otherwise pays the load (tens of
        seconds on CPU) inside whatever called it, e.g. the dispute agent's 60 s budget."""
        async with self._lock:
            await asyncio.to_thread(self._load, model, revision, max_seq_length)

    async def aclose(self) -> None:
        self._models.clear()
