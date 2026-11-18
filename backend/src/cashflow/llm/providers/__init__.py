"""The interface every provider adapter implements. Adapters live in this package only.

An adapter turns one `ProviderRequest` into one `ProviderResponse` and nothing more. It
does not choose models, check budgets, validate answers or write rows: the gateway does,
the same way for every provider. Retries on 408/409/429/5xx stay inside the official SDKs
(2 retries with backoff, `retry-after` honoured); an adapter raises `ProviderError` only
after those are spent, with `retryable` saying whether trying later could help.

The adapters themselves (Anthropic, OpenAI) arrive in phase 2.1b.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from cashflow.llm.types import Usage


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
    max_output_tokens: int
    timeout_s: float


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str  # the JSON answer, not yet validated
    model: str  # the model that actually answered
    usage: Usage
    request_id: str | None = None


class Provider(Protocol):
    name: str

    async def complete(self, request: ProviderRequest) -> ProviderResponse: ...
