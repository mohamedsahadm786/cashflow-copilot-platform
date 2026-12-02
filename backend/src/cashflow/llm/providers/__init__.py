"""The interface every provider adapter implements. Adapters live in this package only.

An adapter turns one `ProviderRequest` into one `ProviderResponse` and nothing more. It
does not choose models, check budgets, validate answers or write rows: the gateway does,
the same way for every provider. Retries on 408/409/429/5xx stay inside the official SDKs
(2 retries with backoff, `retry-after` honoured); an adapter raises `ProviderError` only
after those are spent, with `retryable` saying whether trying later could help.

Adapters: `anthropic.py`, `openai.py` (phase 2.1b), `openrouter.py` (ADR-031: Anthropic's
models through OpenRouter, `global` tier only); `registry.py` builds the ones whose API key
is set. 3.4: `Embedder` (texts → vectors), implemented by `local_embed.py`.

**3.6: one tool-use turn** (`ToolProvider.complete_turn`, the dispute agent's loop). The
adapter sends the prompt, the transcript so far and the tool definitions, and returns what
the model did: called tools (`ToolCall`s) or gave its final answer (JSON text). The
assistant's own content blocks travel back unchanged (`AssistantTurn.blocks`: the provider's
format, thinking blocks included, which the provider requires to be passed back as they
came). `anthropic.py` and `openrouter.py` implement it; the gateway skips a provider
without it, inside the tier, never outside.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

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

    def prompt_chars(self) -> int:
        return len(self.system) + sum(len(m.content) for m in self.messages)


# ---------------------------------------------------------------- tool use (3.6)
@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the model may call. `input_schema` is closed (`additionalProperties: false`,
    every property required): adapters send it as a strict tool."""

    name: str
    description: str
    input_schema: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    input: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool_use_id: str
    content: str  # what the model reads: our JSON, never untrusted text
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class AssistantTurn:
    """The model's turn exactly as the provider returned it (its content blocks)."""

    blocks: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class ToolResults:
    results: tuple[ToolResult, ...]


@dataclass(frozen=True, slots=True)
class UserNote:
    """A short instruction from our code inside the loop (the repair turn)."""

    text: str


TurnItem = AssistantTurn | ToolResults | UserNote


@dataclass(frozen=True, slots=True)
class ToolTurnRequest:
    model: str
    system: str
    first_user: str  # the rendered prompt's user part
    transcript: tuple[TurnItem, ...]  # everything after it, in order
    tools: tuple[ToolSpec, ...]
    json_schema: dict[str, Any]  # the final answer's shape
    schema_name: str
    max_output_tokens: int
    timeout_s: float
    effort: str

    def prompt_chars(self) -> int:
        tools = sum(
            len(t.name) + len(t.description) + len(repr(t.input_schema)) for t in self.tools
        )
        turns = 0
        for item in self.transcript:
            if isinstance(item, AssistantTurn):
                turns += sum(len(repr(b)) for b in item.blocks)
            elif isinstance(item, ToolResults):
                turns += sum(len(r.content) for r in item.results)
            else:
                turns += len(item.text)
        return len(self.system) + len(self.first_user) + tools + turns


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str  # the JSON answer, not yet validated
    model: str  # the model that actually answered
    usage: Usage
    request_id: str | None = None
    # What the provider says it charged (OpenRouter's `usage.cost`, ADR-031). None = the
    # gateway prices the usage from models.toml (Anthropic and OpenAI report no cost).
    cost_usd: Decimal | None = None


class Provider(Protocol):
    name: str

    async def complete(self, request: ProviderRequest) -> ProviderResponse: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class ToolProvider(Protocol):
    """A provider that can run one tool-use turn (3.6). `ProviderResponse.text` is then the
    turn as canonical JSON: `{"stop": "tool_use" | "final", "blocks": [...], "text": ...}`
    (the gateway records and replays it like any answer)."""

    name: str

    async def complete(self, request: ProviderRequest) -> ProviderResponse: ...

    async def complete_turn(self, request: ToolTurnRequest) -> ProviderResponse: ...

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
