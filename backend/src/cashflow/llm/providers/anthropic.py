"""Anthropic adapter: Messages API with structured output and a cached system prompt.

- **Structured output:** `output_config.format` = our schema as JSON Schema, passed through
  the SDK's `transform_schema` (it drops keywords the API doesn't accept, like `maxLength`;
  Pydantic still checks them in the gateway). The first text block is then valid JSON.
- **Caching:** the system part carries `cache_control: ephemeral`. Prompts are versioned
  files whose system part has no variables, so the prefix is byte-identical call to call.
  Below the model's minimum (512 tokens on the 5.5 models) it silently doesn't cache.
- **Effort:** `output_config.effort` per model class (models.toml). Thinking stays adaptive
  (the 5.5 default); its tokens are billed as output and counted in `output_tokens`.
- **Retries:** the SDK's own (2, with backoff, honouring `retry-after`).
- **Tool use (3.6, `complete_turn`):** one Messages call with `tools` (each `strict: true`, so
  its input always fits the schema), `tool_choice` left at `auto` (forcing a tool is a 400 on
  the 5.5 models) and the final answer's schema as `output_config.format`: the model either
  calls tools (`stop_reason = tool_use`) or ends with the JSON answer. The assistant's
  content blocks are returned and sent back unchanged on the next turn (the API requires
  thinking blocks to come back as they were). Top-level `cache_control` caches the growing
  conversation, so each turn re-reads the earlier ones at the cache price.
"""

from __future__ import annotations

import json
from typing import Any, cast

import anthropic
import httpx2
from anthropic.types import Message, MessageParam, OutputConfigParam, TextBlockParam, ToolParam

from cashflow.llm.providers import (
    AssistantTurn,
    ProviderRequest,
    ProviderResponse,
    ToolResults,
    ToolTurnRequest,
    error_from_status,
)
from cashflow.llm.types import ProviderError, Usage

NAME = "anthropic"


class AnthropicProvider:
    name = NAME

    def __init__(
        self, api_key: str, *, max_retries: int = 2, http_client: httpx2.AsyncClient | None = None
    ) -> None:
        # `http_client` is for tests (a MockTransport); production uses the SDK's default.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            max_retries=max_retries,
            http_client=http_client,
            # The gateway's `chat {model}` span is the one GenAI span per call (it carries the
            # tenant, tier and cost). The SDK's own span would count every call twice, and its
            # "content" mode would put prompts on spans (ADR-024).
            open_telemetry=False,
        )

    async def aclose(self) -> None:
        await self._client.close()

    @staticmethod
    def _output_config(effort: str, json_schema: dict[str, Any]) -> OutputConfigParam:
        return cast(
            OutputConfigParam,
            {
                "effort": effort,  # checked against EFFORT_LEVELS by the catalog
                "format": {
                    "type": "json_schema",
                    "schema": anthropic.transform_schema(json_schema),
                },
            },
        )

    @staticmethod
    def _usage(response: Message) -> Usage:
        u = response.usage
        return Usage(
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )

    @staticmethod
    def _messages(request: ToolTurnRequest) -> list[MessageParam]:
        """The conversation in the API's shape; a note after tool results joins their user
        message (tool results must come first in it)."""
        out: list[dict[str, Any]] = [{"role": "user", "content": request.first_user}]
        for item in request.transcript:
            if isinstance(item, AssistantTurn):
                out.append({"role": "assistant", "content": [dict(b) for b in item.blocks]})
            elif isinstance(item, ToolResults):
                out.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": r.tool_use_id,
                                "content": r.content,
                                "is_error": r.is_error,
                            }
                            for r in item.results
                        ],
                    }
                )
            elif out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                out[-1]["content"].append({"type": "text", "text": item.text})
            else:
                out.append({"role": "user", "content": item.text})
        return cast(list[MessageParam], out)

    async def complete_turn(self, request: ToolTurnRequest) -> ProviderResponse:
        tools = cast(
            list[ToolParam],
            [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": dict(t.input_schema),
                    "strict": True,
                }
                for t in request.tools
            ],
        )
        system: list[TextBlockParam] = [
            {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
        ]
        try:
            response = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_output_tokens,
                system=system,
                messages=self._messages(request),
                tools=tools,
                output_config=self._output_config(request.effort, request.json_schema),
                cache_control={"type": "ephemeral"},  # the conversation so far
                timeout=request.timeout_s,
            )
        except anthropic.APIStatusError as exc:
            raise error_from_status(NAME, exc.status_code, exc.message) from exc
        except (anthropic.APIConnectionError, anthropic.APITimeoutError) as exc:
            raise ProviderError(NAME, f"connection: {type(exc).__name__}", retryable=True) from exc

        if response.stop_reason == "refusal":
            raise ProviderError(
                NAME, "the model declined the request", retryable=False, refusal=True
            )
        if response.stop_reason == "max_tokens":
            raise ProviderError(NAME, "answer cut at max_output_tokens", retryable=False)
        blocks = [b.model_dump(mode="json", exclude_none=True) for b in response.content]
        calls = [b for b in blocks if b.get("type") == "tool_use"]
        if response.stop_reason == "tool_use" and calls:
            turn: dict[str, Any] = {"stop": "tool_use", "blocks": blocks, "text": None}
        else:
            text = next((b["text"] for b in blocks if b.get("type") == "text"), None)
            if text is None:
                raise ProviderError(NAME, "no text block in the final answer", retryable=False)
            turn = {"stop": "final", "blocks": blocks, "text": text}
        return ProviderResponse(
            text=json.dumps(turn, ensure_ascii=False, sort_keys=True),
            model=response.model,
            usage=self._usage(response),
            request_id=response._request_id,
        )

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        messages = cast(
            list[MessageParam], [{"role": m.role, "content": m.content} for m in request.messages]
        )
        system: list[TextBlockParam] = [
            {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
        ]
        output_config = cast(
            OutputConfigParam,
            {
                "effort": request.effort,  # checked against EFFORT_LEVELS by the catalog
                "format": {
                    "type": "json_schema",
                    "schema": anthropic.transform_schema(request.json_schema),
                },
            },
        )
        try:
            response = await self._client.messages.create(
                model=request.model,
                max_tokens=request.max_output_tokens,
                system=system,
                messages=messages,
                output_config=output_config,
                timeout=request.timeout_s,
            )
        except anthropic.APIStatusError as exc:
            raise error_from_status(NAME, exc.status_code, exc.message) from exc
        except (anthropic.APIConnectionError, anthropic.APITimeoutError) as exc:
            raise ProviderError(NAME, f"connection: {type(exc).__name__}", retryable=True) from exc

        if response.stop_reason == "refusal":
            raise ProviderError(
                NAME, "the model declined the request", retryable=False, refusal=True
            )
        if response.stop_reason == "max_tokens":
            # Cut-off JSON can't be repaired by asking again with the same cap.
            raise ProviderError(NAME, "answer cut at max_output_tokens", retryable=False)
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ProviderError(NAME, "no text block in the answer", retryable=False)

        u = response.usage
        return ProviderResponse(
            text=text,
            model=response.model,
            usage=Usage(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_input_tokens or 0,
                cache_write_tokens=u.cache_creation_input_tokens or 0,
            ),
            request_id=response._request_id,
        )
