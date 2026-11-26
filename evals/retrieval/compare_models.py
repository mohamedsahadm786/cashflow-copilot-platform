"""Choose the embedding model by measurement (phase 3.4; BLUEPRINT §22 q4, ADR-025).

    cd backend && uv run --group embed python ../evals/retrieval/compare_models.py --model bge-m3
    ... --model qwen3-0.6b      ... --model gte-multilingual      (ONE model per run)

Each run downloads one candidate (pinned commit, weights only: no ONNX copies), embeds the
25 past disputes and the in-scope queries (English + Arabic) through the gateway (`embed`,
live, local CPU), ranks the disputes by cosine (vector-only, exact) and writes one entry of
`evals/retrieval/model_comparison.json`: quality (recall@5, hit@5, MRR; Arabic separately),
cost on this laptop (peak process RAM, embed time per text, download size) and the model's
licence and revision. One model per process, so each one's memory is released before the
next loads (8 GB laptop).

**The decision rule** (approved 26 Nov 2026): best quality first; if two are within ~0.03 on
both recall@5 and MRR, the lighter one (the worker runs next to Docker on 8 GB). The chosen
model then goes into `models.toml [embedding]`; the recordings and the retrieval gate use it.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import dataclasses
import datetime as dt
import io
import json
import math
import os
import sys
import time
import uuid
from decimal import Decimal
from typing import Any

from cashflow.db.enums import LlmMode
from cashflow.llm.catalog import EmbeddingSpec, load_catalog
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers.local_embed import LocalEmbedder
from cashflow.llm.types import CallContext
from retrieval_cases import HERE, Case, corpus_disputes, dispute_text, load_cases, score

OUT = HERE / "model_comparison.json"
TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a14")  # fixed: part of nothing secret
WEIGHTS = ["*.json", "*.txt", "*.model", "1_Pooling/*", "2_Normalize/*"]


@dataclasses.dataclass(frozen=True)
class Candidate:
    spec: EmbeddingSpec
    licence: str
    weights: str  # the weights file to fetch (the repos also hold ONNX copies)
    remote_code: str | None = None  # the pinned commit of code the model needs


CANDIDATES = {
    "bge-m3": Candidate(
        EmbeddingSpec(
            "local",
            "BAAI/bge-m3",
            "5617a9f61b028005a4858fdac845db406aefb181",
            1024,
            512,
            16,
            {"query": "", "document": ""},
        ),
        "MIT",
        "pytorch_model.bin",
    ),
    "qwen3-0.6b": Candidate(
        EmbeddingSpec(
            "local",
            "Qwen/Qwen3-Embedding-0.6B",
            "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
            1024,
            512,
            16,
            {
                # The model card's own query instruction (config_sentence_transformers.json).
                "query": "Instruct: Given a web search query, retrieve relevant passages "
                "that answer the query\nQuery:",
                "document": "",
            },
        ),
        "Apache-2.0",
        "model.safetensors",
    ),
    "gte-multilingual": Candidate(
        EmbeddingSpec(
            "local",
            "Alibaba-NLP/gte-multilingual-base",
            # 9bbca17 (5 Jul 2025), not main (6dde5e2, 21 Nov 2026: < 14 days old, and it
            # needs transformers 5.23, also < 14 days old).
            "9bbca17d9273fd0d03d5725c7a4b0f6b45142062",
            768,
            512,
            16,
            {"query": "", "document": ""},
        ),
        "Apache-2.0",
        "model.safetensors",
        # Its architecture is Python code in another repo (Alibaba-NLP/new-impl), pinned.
        remote_code="40ced75c3017eb27626c9d4ea981bde21a2662f4",
    ),
}


class _Counters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def peak_rss_mb() -> int:
    """This process's peak resident memory (Windows working set; ru_maxrss elsewhere)."""
    if sys.platform == "win32":
        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p  # a HANDLE is 64-bit
        get_info = kernel32.K32GetProcessMemoryInfo
        get_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Counters), ctypes.c_ulong]
        if not get_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise OSError("GetProcessMemoryInfo failed")
        return round(int(counters.PeakWorkingSetSize) / 2**20)
    import resource

    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


def download(c: Candidate) -> int:
    """Fetch the pinned files; returns their size in bytes (from the hub's own listing)."""
    from huggingface_hub import HfApi, snapshot_download

    patterns = [*WEIGHTS, c.weights, "*.py"]
    snapshot_download(c.spec.model, revision=c.spec.revision, allow_patterns=patterns)
    info = HfApi().model_info(c.spec.model, revision=c.spec.revision, files_metadata=True)
    import fnmatch

    return sum(
        s.size or 0
        for s in info.siblings or []
        if any(fnmatch.fnmatch(s.rfilename, p) for p in patterns)
    )


def _cosine_rank(query: tuple[float, ...], docs: dict[str, tuple[float, ...]]) -> list[str]:
    """Exact ranking; the vectors are unit length, so cosine = dot product."""
    scores = {
        ref: math.fsum(a * b for a, b in zip(query, v, strict=True)) for ref, v in docs.items()
    }
    return sorted(scores, key=lambda ref: -scores[ref])


async def measure(name: str) -> dict[str, Any]:
    c = CANDIDATES[name]
    started = time.perf_counter()
    size = download(c)
    download_s = time.perf_counter() - started
    catalog = dataclasses.replace(load_catalog(), embedding=c.spec)
    remote = {c.spec.model: c.remote_code} if c.remote_code else {}
    gateway, usage = offline_gateway(
        LlmMode.LIVE, {}, Decimal(0), catalog=catalog, embedder=LocalEmbedder(remote_code=remote)
    )
    ctx = CallContext(workflow_id="model-comparison-3.4")

    async def embed(texts: list[str], kind: str) -> tuple[tuple[tuple[float, ...], ...], float]:
        t0 = time.perf_counter()
        result = await gateway.embed(tenant_id=TENANT, texts=texts, kind=kind, ctx=ctx)  # type: ignore[arg-type]
        return result.vectors, (time.perf_counter() - t0) * 1000 / len(texts)

    t0 = time.perf_counter()
    await embed(["warm-up"], "document")  # loads the model
    load_s = time.perf_counter() - t0
    disputes = corpus_disputes()
    doc_vectors, doc_ms = await embed([dispute_text(d) for d in disputes], "document")
    docs = {d["id"]: v for d, v in zip(disputes, doc_vectors, strict=True)}
    cases, scope = load_cases()
    query_vectors, query_ms = await embed([q.query for q in cases], "query")
    ranked = {case.id: _cosine_rank(v, docs) for case, v in zip(cases, query_vectors, strict=True)}
    return {
        "model": c.spec.model,
        "revision": c.spec.revision,
        "licence": c.licence,
        "commercial_use": True,  # MIT / Apache-2.0: both allow it (checked on the model cards)
        "remote_code": c.remote_code,
        "dim": c.spec.dim,
        "max_seq_length": c.spec.max_seq_length,
        "prompts": c.spec.prompts,
        "download_mb": round(size / 1e6),
        "download_s": round(download_s),
        "load_s": round(load_s, 1),
        "peak_rss_mb": peak_rss_mb(),
        "embed_ms_per_document": round(doc_ms),
        "embed_ms_per_query": round(query_ms),
        "tokens_embedded": sum(r.usage.input_tokens for r in usage.rows),
        "scope": scope,
        "vector_only": score(ranked, cases),
        "misses": _misses(ranked, cases),
        "measured_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "machine": "laptop: AMD Ryzen 5 5600H (6 cores), 8 GB RAM, CPU only, torch 2.15.0+cpu",
        "dtype": "float32",
    }


def _misses(ranked: dict[str, list[str]], cases: list[Case]) -> dict[str, list[str]]:
    """Per case, the expected chunks NOT in the top 5 (what to look at)."""
    return {
        c.id: sorted(c.expected - set(ranked[c.id][:5]))
        for c in cases
        if c.expected - set(ranked[c.id][:5])
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", required=True, choices=sorted(CANDIDATES))
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    entry = asyncio.run(measure(args.model))
    results = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    results[args.model] = entry
    OUT.write_text(
        json.dumps(results, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        json.dumps({k: v for k, v in entry.items() if k != "scope"}, indent=1, ensure_ascii=False)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
