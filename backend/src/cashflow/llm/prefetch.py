"""Fill the embedding model cache before the worker needs it (6.1, ADR-036).

    docker run --rm -v cashflow-models:/models cashflow-backend-embed:dev \\
        python -m cashflow.llm.prefetch

The embed image carries the code (CPU torch, sentence-transformers) but never the weights:
they are fetched at run time into HF_HOME (a writable volume, `/models` in the image) at the
exact `revision` pinned in `llm/models.toml` (a Hugging Face commit, ADR-025). The revision
is not an environment setting on purpose: a different revision gives different vectors, so
changing it is a code change with a re-record and a re-embed.

This command downloads exactly the files the model loads (not the whole repository), then
embeds one short text so a broken download fails here, not on the first customer email.
Afterwards the worker can run with HF_HUB_OFFLINE=1: huggingface_hub then reads the pinned
commit from the cache and never calls the hub.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time

from cashflow.llm.catalog import load_catalog
from cashflow.llm.providers.local_embed import LocalEmbedder


async def _prefetch() -> int:
    spec = load_catalog().embedding
    embedder = LocalEmbedder()
    started = time.monotonic()
    result = await embedder.embed(
        ["warm-up"],
        model=spec.model,
        revision=spec.revision,
        max_seq_length=spec.max_seq_length,
        batch_size=1,
        prompt=spec.prompts.get("document", ""),
    )
    await embedder.aclose()
    dim = len(result.vectors[0])
    if dim != spec.dim:
        sys.stderr.write(
            f"prefetch: {spec.model} gave {dim} dimensions, models.toml says {spec.dim}\n"
        )
        return 1
    sys.stdout.write(
        f"prefetch: {spec.model}@{spec.revision} ready in {os.environ.get('HF_HOME', '~/.cache')}"
        f" ({dim} dims, {time.monotonic() - started:.0f} s)\n"
    )
    return 0


def main() -> None:
    sys.exit(asyncio.run(_prefetch()))


if __name__ == "__main__":
    main()
