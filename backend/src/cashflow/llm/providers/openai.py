"""OpenAI adapter: Responses API with a strict JSON schema.

- **Structured output:** `text.format` = `json_schema` with `strict: true`. Strict mode
  needs every object closed (`additionalProperties: false`) and every property listed in
  `required`; `strict_schema()` makes our Pydantic schema fit (Pydantic still validates).
- **Caching:** automatic on OpenAI for prefixes of 1,024+ tokens; nothing to mark. The
  system part goes in `instructions`, first, so the prefix stays stable.
- **Privacy:** `store=False`, so OpenAI keeps no copy of the conversation for later use.
- **Usage:** `input_tokens` includes the cached ones; we split them so the cost uses the
  cached price for those (the price page lists no cache-write surcharge).
"""

from __future__ import annotations

import copy
from typing import Any, cast

import httpx2
import openai
from openai.types.responses import ResponseInputParam, ResponseTextConfigParam
from openai.types.shared_params import Reasoning

from cashflow.llm.providers import ProviderRequest, ProviderResponse, error_from_status
from cashflow.llm.types import ProviderError, Usage

NAME = "openai"


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy of a JSON schema that fits OpenAI strict mode."""
    out = copy.deepcopy(schema)

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            node.pop("default", None)  # strict mode rejects defaults; Pydantic applies them
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(out)
    return out


class OpenAIProvider:
    name = NAME

    def __init__(
        self, api_key: str, *, max_retries: int = 2, http_client: httpx2.AsyncClient | None = None
    ) -> None:
        # `http_client` is for tests (a MockTransport); production uses the SDK's default.
        self._client = openai.AsyncOpenAI(
            api_key=api_key, max_retries=max_retries, http_client=http_client
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(self, request: ProviderRequest) -> ProviderResponse:
        conversation = cast(
            ResponseInputParam, [{"role": m.role, "content": m.content} for m in request.messages]
        )
        text_format: ResponseTextConfigParam = {
            "format": {
                "type": "json_schema",
                "name": request.schema_name,
                "schema": strict_schema(request.json_schema),
                "strict": True,
            }
        }
        reasoning = cast(Reasoning, {"effort": request.effort})  # checked by the catalog
        try:
            response = await self._client.responses.create(
                model=request.model,
                instructions=request.system,
                input=conversation,
                text=text_format,
                reasoning=reasoning,
                max_output_tokens=request.max_output_tokens,
                store=False,
                timeout=request.timeout_s,
            )
        except openai.APIStatusError as exc:
            raise error_from_status(NAME, exc.status_code, exc.message) from exc
        except (openai.APIConnectionError, openai.APITimeoutError) as exc:
            raise ProviderError(NAME, f"connection: {type(exc).__name__}", retryable=True) from exc

        if response.status == "incomplete":
            reason = response.incomplete_details.reason if response.incomplete_details else None
            raise ProviderError(NAME, f"answer incomplete ({reason})", retryable=False)
        for item in response.output:
            if item.type == "message" and any(c.type == "refusal" for c in item.content):
                raise ProviderError(
                    NAME, "the model declined the request", retryable=False, refusal=True
                )
        text = response.output_text
        if not text:
            raise ProviderError(NAME, "no text in the answer", retryable=False)

        u = response.usage
        cached = u.input_tokens_details.cached_tokens if u else 0
        return ProviderResponse(
            text=text,
            model=response.model,
            usage=Usage(
                input_tokens=(u.input_tokens - cached) if u else 0,
                output_tokens=u.output_tokens if u else 0,
                cache_read_tokens=cached,
            ),
            request_id=response._request_id,
        )
