"""What callers give the gateway, what they get back, and the errors they must handle.

Errors are split by what the caller should do next (a Temporal activity maps them in 2.3):
- retry later: `ProviderUnavailable`, `ProviderError(retryable=True)`, `BudgetExceeded`
  (the budget resets tomorrow; the workflow waits and alerts, it never skips the work)
- never retry, send to a human: `SchemaError`
- a bug or a missing setup, fail loudly: `PromptError`, `FixtureMissing`, `TenantNotAllowed`,
  `ToolsNotAllowed` (tool definitions on a quarantined call, 3.6)
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from cashflow.db.enums import LlmCallStatus, LlmMode, ResidencyTier


class AiSchema(BaseModel):
    """Base for every AI answer schema (section 13.4).

    `schema_version` goes into the fixture key: change the fields, bump the version, and
    old recordings stop matching instead of replaying answers of the wrong shape. Unknown
    fields are rejected, so a model can't smuggle extra keys past validation.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: ClassVar[int] = 1


@dataclass(frozen=True, slots=True)
class PromptRef:
    """A prompt file: `llm/prompts/{name}/v{version}.md`."""

    name: str
    version: int

    def __str__(self) -> str:
        return f"{self.name}@v{self.version}"


@dataclass(frozen=True, slots=True)
class CallContext:
    """Where the call comes from. `quarantined` = the prompt holds untrusted text (ADR-008)."""

    workflow_id: str | None = None
    trace_id: str | None = None
    quarantined: bool = False


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )


@dataclass(frozen=True, slots=True)
class GatewayResult[T: AiSchema]:
    value: T
    provider: str
    model: str
    usage: Usage
    cost_usd: Decimal
    status: LlmCallStatus  # OK or REPAIRED
    mode: LlmMode
    tier: ResidencyTier


@dataclass(frozen=True, slots=True)
class EmbedResult:
    """`LlmGateway.embed()`: one unit-length vector per text, in order (3.4)."""

    vectors: tuple[tuple[float, ...], ...]
    model: str
    dim: int
    mode: LlmMode
    tier: ResidencyTier


@dataclass(frozen=True, slots=True)
class TenantPolicy:
    """What the gateway needs to know about a tenant before any call."""

    tenant_id: uuid.UUID
    tier: ResidencyTier
    daily_budget_usd: Decimal


# ---------------------------------------------------------------- errors
class LlmError(Exception):
    """Base for everything the gateway raises on purpose."""


class TenantNotAllowed(LlmError):
    """The tenant doesn't exist or is suspended: no AI work runs for it."""


class PromptError(LlmError):
    """The prompt file is missing or doesn't match the variables (a bug, not bad luck)."""


class ToolsNotAllowed(LlmError):
    """Tool definitions on a quarantined call (ADR-008 layer 1): a call that holds untrusted
    text must never be able to act. A bug in the caller, refused before anything runs."""


class FixtureMissing(LlmError):
    """Replay mode and nothing recorded for this exact request. Record it on purpose."""


class BudgetExceeded(LlmError):
    def __init__(self, tenant_id: uuid.UUID, spent_usd: Decimal, budget_usd: Decimal) -> None:
        super().__init__(
            f"tenant {tenant_id}: daily LLM budget ${budget_usd} reached (spent ${spent_usd})"
        )
        self.spent_usd = spent_usd
        self.budget_usd = budget_usd


class ProviderUnavailable(LlmError):
    """No provider allowed in the tenant's tier can take the call. Never falls back outside."""


class ProviderError(LlmError):
    """The provider failed after its own retries (the SDKs retry 408/409/429/5xx twice)."""

    def __init__(
        self, provider: str, message: str, *, retryable: bool, refusal: bool = False
    ) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.message = message
        self.retryable = retryable
        # 3.8: the model itself declined (a safety refusal). That is an ANSWER to this exact
        # request, so a recording keeps it and replay raises it again (`fixtures.Recording`).
        self.refusal = refusal


class SchemaError(LlmError):
    """The answer still didn't fit the schema after one repair. A human reviews it."""
