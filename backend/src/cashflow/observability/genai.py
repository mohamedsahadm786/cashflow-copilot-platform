"""The attributes of an LLM-call span (OpenTelemetry GenAI semantic conventions, phase 2.5).

The GenAI conventions are still marked *Development* upstream, so every name lives here:
if one is renamed, this file changes and nothing else does.
https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/

**Never the prompt or the answer.** They hold tenant data (invoices, payers, amounts), and a
trace backend is not inside the tenant's residency tier. A span carries what the call *was*
(model, tokens, cost, status, prompt version), never what it *said*.
"""

from __future__ import annotations

import json

from opentelemetry.trace import Span, Status, StatusCode

from cashflow.db.enums import LlmCallStatus, LlmTask
from cashflow.llm.usage import UsageRecord

# Standard (gen_ai.*)
OPERATION = "gen_ai.operation.name"
PROVIDER = "gen_ai.provider.name"
REQUEST_MODEL = "gen_ai.request.model"
RESPONSE_MODEL = "gen_ai.response.model"
INPUT_TOKENS = "gen_ai.usage.input_tokens"  # SHOULD include cached tokens (the spec's note)
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
CACHE_READ = "gen_ai.usage.cache_read.input_tokens"
CACHE_WRITE = "gen_ai.usage.cache_write.input_tokens"
# Langfuse's own names (it prices from its table otherwise, without our cache writes: 2.5 proof)
LANGFUSE_USAGE = "langfuse.observation.usage_details"
LANGFUSE_COST = "langfuse.observation.cost_details"
# Ours (cashflow.*): what an AR platform needs to answer "who, which prompt, how much"
TENANT = "cashflow.tenant_id"
TIER = "cashflow.residency_tier"
TASK = "cashflow.llm.task"
PROMPT = "cashflow.llm.prompt"
MODE = "cashflow.llm.mode"
QUARANTINED = "cashflow.llm.quarantined"
STATUS = "cashflow.llm.status"
COST = "cashflow.llm.cost_usd"
LATENCY = "cashflow.llm.latency_ms"

CHAT = "chat"  # every `complete()` call is a structured chat completion
EMBEDDINGS = "embeddings"  # `embed()` (3.4): the convention's own operation name


def record_llm_call(span: Span, record: UsageRecord) -> None:
    """Put one finished call (the same facts as its `llm_usage` row) on its span."""
    if not span.is_recording():
        return
    operation = EMBEDDINGS if record.task is LlmTask.EMBED else CHAT
    if record.model:
        span.update_name(f"{operation} {record.model}")  # the convention: "{operation} {model}"
    u = record.usage
    attributes: dict[str, str | int | float | bool] = {
        OPERATION: operation,
        TENANT: str(record.tenant_id),
        TIER: record.tier.value,
        TASK: record.task.value,
        PROMPT: str(record.prompt),
        MODE: record.mode.value,
        QUARANTINED: record.quarantined,
        STATUS: record.status.value,
        COST: float(record.cost_usd),
        INPUT_TOKENS: u.input_tokens + u.cache_read_tokens + u.cache_write_tokens,
        OUTPUT_TOKENS: u.output_tokens,
        CACHE_READ: u.cache_read_tokens,
        CACHE_WRITE: u.cache_write_tokens,
        LANGFUSE_USAGE: json.dumps(
            {
                "input": u.input_tokens,
                "output": u.output_tokens,
                "cache_read_input_tokens": u.cache_read_tokens,
                "cache_creation_input_tokens": u.cache_write_tokens,
            }
        ),
        LANGFUSE_COST: json.dumps({"total": float(record.cost_usd)}),
        LATENCY: record.latency_ms,
    }
    if record.provider:
        attributes[PROVIDER] = record.provider
    if record.model:
        attributes[REQUEST_MODEL] = record.model
        attributes[RESPONSE_MODEL] = record.model
    span.set_attributes(attributes)
    if record.status not in (LlmCallStatus.OK, LlmCallStatus.REPAIRED):
        span.set_status(Status(StatusCode.ERROR, record.status.value))
