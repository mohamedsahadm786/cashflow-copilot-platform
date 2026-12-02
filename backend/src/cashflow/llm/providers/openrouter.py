"""OpenRouter adapter: Anthropic's models through OpenRouter's OpenAI-compatible Chat
Completions API, **pinned to Anthropic as the only upstream** (ADR-031, `global` tier only).

- **Endpoint:** `POST https://openrouter.ai/api/v1/chat/completions`, `Authorization: Bearer`.
  Called with the `openai` SDK (already pinned for `openai.py`) pointed at OpenRouter's base
  URL, so timeouts and retries are the same as the other adapters: 2 SDK retries with
  backoff on 408/409/429/5xx, `retry-after` honoured. **402 (no credit) is never retried**:
  it is a permanent `ProviderError` (the SDK doesn't retry it, and the gateway doesn't fall
  back on a non-retryable error).
- **Routing (every request):** `provider = {"only": ["anthropic"], "allow_fallbacks": false,
  "require_parameters": true, "data_collection": "deny"}`: Anthropic's own API or nothing
  (never Bedrock, Vertex or Azure behind our back), and never an endpoint that would ignore
  our structured-output parameter. The answer's `provider` field is checked too: anything
  but Anthropic is a permanent error, never a used answer. `zdr: true` is NOT set:
  OpenRouter's ZDR list excludes Anthropic's first-party endpoint, so ZDR + Anthropic-only
  would leave no endpoint. Data retention is then Anthropic's API policy, the same as our
  direct `anthropic` adapter.
- **Structured output:** `response_format = json_schema` (strict), the schema passed through
  Anthropic's own `transform_schema` (what the direct adapter sends; Pydantic still checks
  the dropped keywords in the gateway).
- **Effort:** `reasoning.effort` (OpenRouter maps it to Anthropic's effort).
- **Caching:** `cache_control: ephemeral` on the system part (an explicit breakpoint, as in
  `anthropic.py`); a tool turn also sets the top-level `cache_control` (automatic caching of
  the growing conversation). Reported as `prompt_tokens_details.cached_tokens` (read) and
  `cache_write_tokens` (written); `prompt_tokens` includes both, so the adapter subtracts
  them, as `openai.py` does.
- **Cost:** OpenRouter returns the real charge in `usage.cost` (credits = USD). It is passed
  back as `ProviderResponse.cost_usd`, and the gateway books it instead of the catalog price.
- **Errors:** a non-2xx → `error_from_status`. A **200 with an `error` body** (a failure after
  the upstream accepted the request) is read as that error's code. `finish_reason`:
  `length` → cut (permanent), `content_filter` / a refusal → refusal (permanent, recorded),
  `error` → retryable.
- **Tool use (3.6, `complete_turn`):** OpenAI-format `tools` (`strict: true`), `tool_choice`
  left at auto, the final answer's schema as `response_format`. The assistant's turn is
  returned in **Anthropic's block shape** (`text`, `tool_use` with `id`/`name`/`input`), so the
  gateway's fixture key (`turn_key_parts`) and the dispute agent read it the same whichever
  provider answered; `reasoning_details` travel back unchanged in their own block, as
  OpenRouter requires for thinking models in a tool loop.
- **No app-identifying headers** (`HTTP-Referer`, `X-OpenRouter-Title`): optional, and they
  would name the project to an outside service.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any

import anthropic
import httpx2
import openai

from cashflow.llm.providers import (
    AssistantTurn,
    ProviderRequest,
    ProviderResponse,
    ToolResults,
    ToolTurnRequest,
    error_from_status,
)
from cashflow.llm.types import ProviderError, Usage

NAME = "openrouter"
BASE_URL = "https://openrouter.ai/api/v1"
UPSTREAM = "anthropic"  # OpenRouter's slug for Anthropic's own API
# Sent on every request (ADR-031). A test pins every key.
ROUTING: dict[str, Any] = {
    "only": [UPSTREAM],
    "allow_fallbacks": False,
    "require_parameters": True,
    "data_collection": "deny",
}
EPHEMERAL = {"type": "ephemeral"}
ERROR_PREFIX = "ERROR: "  # Chat Completions has no `is_error` on a tool result


def _usage(body: dict[str, Any]) -> tuple[Usage, Decimal | None]:
    u = body.get("usage") or {}
    details = u.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0)
    written = int(details.get("cache_write_tokens") or 0)
    prompt = int(u.get("prompt_tokens") or 0)
    usage = Usage(
        input_tokens=max(prompt - cached - written, 0),
        output_tokens=int(u.get("completion_tokens") or 0),
        cache_read_tokens=cached,
        cache_write_tokens=written,
    )
    cost: Decimal | None = None
    if u.get("cost") is not None:
        try:
            cost = Decimal(str(u["cost"]))
        except InvalidOperation:
            cost = None
    return usage, cost if cost is not None and cost.is_finite() and cost >= 0 else None


def _model(body: dict[str, Any], requested: str) -> str:
    """The model that answered. OpenRouter may name a dated snapshot of the requested id
    (`anthropic/claude-sonnet-5.5-20260928`): booked under the catalog id, whose price it is."""
    answered = str(body.get("model") or requested)
    return requested if answered.startswith(requested) else answered


class OpenRouterProvider:
    name = NAME

    def __init__(
        self, api_key: str, *, max_retries: int = 2, http_client: httpx2.AsyncClient | None = None
    ) -> None:
        # `http_client` is for tests (a MockTransport); production uses the SDK's default.
        self._client = openai.AsyncOpenAI(
            api_key=api_key, base_url=BASE_URL, max_retries=max_retries, http_client=http_client
        )

    async def aclose(self) -> None:
        await self._client.close()

    @staticmethod
    def _response_format(name: str, json_schema: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "json_schema",
            "json_schema": {
                "name": name,
                "strict": True,
                "schema": anthropic.transform_schema(json_schema),
            },
        }

    @staticmethod
    def _system(text: str) -> dict[str, Any]:
        return {
            "role": "system",
            "content": [{"type": "text", "text": text, "cache_control": EPHEMERAL}],
        }

    async def _post(self, params: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        """One Chat Completions call → the response body; every failure as a ProviderError."""
        extra = {
            k: params.pop(k) for k in ("provider", "reasoning", "cache_control") if k in params
        }
        try:
            raw = await self._client.chat.completions.with_raw_response.create(
                **params, extra_body=extra, timeout=timeout_s
            )
        except openai.APIStatusError as exc:
            raise error_from_status(NAME, exc.status_code, exc.message) from exc
        except (openai.APIConnectionError, openai.APITimeoutError) as exc:
            raise ProviderError(NAME, f"connection: {type(exc).__name__}", retryable=True) from exc
        try:
            body = raw.http_response.json()
        except ValueError as exc:
            raise ProviderError(NAME, "the answer is not JSON", retryable=True) from exc
        if not isinstance(body, dict):
            raise ProviderError(NAME, "the answer is not a JSON object", retryable=True)
        error = body.get("error")
        if error:
            # A 200 carrying an error: the upstream failed after accepting the request.
            err = error if isinstance(error, dict) else {"message": str(error)}
            code = err.get("code")
            status = code if isinstance(code, int) else 502
            raise error_from_status(NAME, status, str(err.get("message") or "error"))
        upstream = body.get("provider")
        if upstream is not None and str(upstream).lower() != UPSTREAM:
            # The pin above makes this impossible; if it ever happens, the answer is not used
            # and the call fails loudly (the request already left: that is for the ADR log).
            raise ProviderError(NAME, f"answered by {upstream!r}, not {UPSTREAM}", retryable=False)
        return body

    @staticmethod
    def _choice(body: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        choices = body.get("choices") or []
        if not choices:
            raise ProviderError(NAME, "no choice in the answer", retryable=True)
        choice = choices[0]
        message = choice.get("message") or {}
        finish = choice.get("finish_reason")
        if (
            message.get("refusal")
            or choice.get("native_finish_reason") == "refusal"
            or finish == "content_filter"
        ):
            raise ProviderError(
                NAME, "the model declined the request", retryable=False, refusal=True
            )
        if finish == "length":
            # Cut-off JSON can't be repaired by asking again with the same cap.
            raise ProviderError(NAME, "answer cut at max_output_tokens", retryable=False)
        if finish == "error":
            raise ProviderError(NAME, "the upstream failed mid-answer", retryable=True)
        return message, finish

    def _response(self, body: dict[str, Any], text: str, requested: str) -> ProviderResponse:
        usage, cost = _usage(body)
        return ProviderResponse(
            text=text,
            model=_model(body, requested),
            usage=usage,
            request_id=body.get("id"),
            cost_usd=cost,
        )

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        messages = [self._system(request.system)] + [
            {"role": m.role, "content": m.content} for m in request.messages
        ]
        body = await self._post(
            {
                "model": request.model,
                "messages": messages,
                "response_format": self._response_format(request.schema_name, request.json_schema),
                "max_tokens": request.max_output_tokens,
                "reasoning": {"effort": request.effort},  # checked by the catalog
                "provider": ROUTING,
            },
            request.timeout_s,
        )
        message, _ = self._choice(body)
        text = message.get("content")
        if not isinstance(text, str) or not text:
            raise ProviderError(NAME, "no text in the answer", retryable=False)
        return self._response(body, text, request.model)

    # ------------------------------------------------------------ tool use (3.6)
    @staticmethod
    def _messages(request: ToolTurnRequest) -> list[dict[str, Any]]:
        """The conversation in Chat Completions' shape, from our provider-neutral transcript
        (assistant turns in Anthropic's block shape, as this adapter returns them)."""
        out: list[dict[str, Any]] = [
            OpenRouterProvider._system(request.system),
            {"role": "user", "content": request.first_user},
        ]
        for item in request.transcript:
            if isinstance(item, AssistantTurn):
                text = "".join(b.get("text", "") for b in item.blocks if b.get("type") == "text")
                calls = [
                    {
                        "id": b["id"],
                        "type": "function",
                        "function": {
                            "name": b["name"],
                            "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False),
                        },
                    }
                    for b in item.blocks
                    if b.get("type") == "tool_use"
                ]
                turn: dict[str, Any] = {"role": "assistant", "content": text or None}
                if calls:
                    turn["tool_calls"] = calls
                details = [
                    d
                    for b in item.blocks
                    if b.get("type") == "reasoning_details"
                    for d in b.get("details") or []
                ]
                if details:
                    turn["reasoning_details"] = details
                out.append(turn)
            elif isinstance(item, ToolResults):
                out.extend(
                    {
                        "role": "tool",
                        "tool_call_id": r.tool_use_id,
                        "content": (ERROR_PREFIX + r.content) if r.is_error else r.content,
                    }
                    for r in item.results
                )
            else:
                out.append({"role": "user", "content": item.text})
        return out

    async def complete_turn(self, request: ToolTurnRequest) -> ProviderResponse:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": dict(t.input_schema),
                    "strict": True,
                },
            }
            for t in request.tools
        ]
        body = await self._post(
            {
                "model": request.model,
                "messages": self._messages(request),
                "tools": tools,
                "response_format": self._response_format(request.schema_name, request.json_schema),
                "max_tokens": request.max_output_tokens,
                "reasoning": {"effort": request.effort},
                "cache_control": EPHEMERAL,  # the conversation so far
                "provider": ROUTING,
            },
            request.timeout_s,
        )
        message, finish = self._choice(body)
        blocks: list[dict[str, Any]] = []
        if message.get("reasoning_details"):
            blocks.append({"type": "reasoning_details", "details": message["reasoning_details"]})
        content = message.get("content")
        if isinstance(content, str) and content:
            blocks.append({"type": "text", "text": content})
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            try:
                arguments = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError as exc:
                raise ProviderError(
                    NAME, "tool call arguments are not JSON", retryable=False
                ) from exc
            blocks.append(
                {"type": "tool_use", "id": call["id"], "name": fn.get("name"), "input": arguments}
            )
        calls = [b for b in blocks if b["type"] == "tool_use"]
        if finish == "tool_calls" and calls:
            turn: dict[str, Any] = {"stop": "tool_use", "blocks": blocks, "text": None}
        else:
            if not isinstance(content, str) or not content:
                raise ProviderError(NAME, "no text in the final answer", retryable=False)
            turn = {"stop": "final", "blocks": blocks, "text": content}
        return self._response(
            body, json.dumps(turn, ensure_ascii=False, sort_keys=True), request.model
        )
