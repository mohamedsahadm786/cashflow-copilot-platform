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
"""

from __future__ import annotations

from typing import cast

import anthropic
import httpx2
from anthropic.types import MessageParam, OutputConfigParam, TextBlockParam

from cashflow.llm.providers import ProviderRequest, ProviderResponse, error_from_status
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
            raise ProviderError(NAME, "the model declined the request", retryable=False)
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
