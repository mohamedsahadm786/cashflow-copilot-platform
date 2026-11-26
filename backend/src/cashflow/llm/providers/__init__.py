"""The interface every provider adapter implements. Adapters live in this package only.

An adapter turns one `ProviderRequest` into one `ProviderResponse` and nothing more. It
does not choose models, check budgets, validate answers or write rows: the gateway does,
the same way for every provider. Retries on 408/409/429/5xx stay inside the official SDKs
(2 retries with backoff, `retry-after` honoured); an adapter raises `ProviderError` only
after those are spent, with `retryable` saying whether trying later could help.

Adapters: `anthropic.py`, `openai.py` (phase 2.1b); `registry.py` builds the ones whose
API key is set. 3.4: `Embedder` (texts → vectors), implemented by `local_embed.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from cashflow.llm.types import ProviderError, Usage

# Worth trying again later: timeout, conflict, rate limit, and any server-side failure.
RETRYABLE_STATUS = frozenset({408, 409, 429})


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    model: str
    system: str  # fixed text: the adapter marks it cacheable
    messages: tuple[Message, ...]
    json_schema: dict[str, Any]  # the answer must be one JSON object of this shape
    schema_name: str  # OpenAI names the format; must match ^[A-Za-z0-9_-]{1,64}$
    max_output_tokens: int  # includes thinking/reasoning tokens on both providers
    timeout_s: float
    effort: str  # "low" | "medium" | "high", per model class in models.toml


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str  # the JSON answer, not yet validated
    model: str  # the model that actually answered
    usage: Usage
    request_id: str | None = None


class Provider(Protocol):
    name: str

    async def complete(self, request: ProviderRequest) -> ProviderResponse: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class EmbedResponse:
    vectors: list[list[float]]  # one per text, unit length (cosine = dot product)
    input_tokens: int  # after truncation at max_seq_length: what the model actually read


class Embedder(Protocol):
    """An embedding model (phase 3.4). Like a chat adapter it only turns texts into vectors:
    the gateway picks the model, applies the prompt, records and writes `llm_usage`."""

    name: str

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        revision: str,
        max_seq_length: int,
        batch_size: int,
        prompt: str,
    ) -> EmbedResponse: ...

    async def aclose(self) -> None: ...


def error_from_status(provider: str, status: int, message: str) -> ProviderError:
    """An HTTP error the SDK gave up on (after its own retries), as a ProviderError.

    401/403/400 are ours to fix (key, permissions, request shape): retrying won't help.
    """
    retryable = status in RETRYABLE_STATUS or status >= 500
    return ProviderError(provider, f"HTTP {status}: {message[:300]}", retryable=retryable)
