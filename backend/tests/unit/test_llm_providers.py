"""The provider adapters against a fake HTTP server (httpx2.MockTransport): no network.

The real SDKs build and parse every request, so these tests catch a wrong parameter
name or a response field read from the wrong place, the bugs a hand-made fake would hide.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, ClassVar

import httpx2
import pytest

from cashflow.llm.providers import (
    AssistantTurn,
    Message,
    ProviderRequest,
    ToolResult,
    ToolResults,
    ToolSpec,
    ToolTurnRequest,
    UserNote,
)
from cashflow.llm.providers.anthropic import AnthropicProvider
from cashflow.llm.providers.openai import OpenAIProvider, strict_schema
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.types import AiSchema, ProviderError, Usage
from tests.conftest import make_settings

ANSWER = '{"invoice_ids": ["INV-1043"], "confidence": 0.9}'


class Verdict(AiSchema):
    schema_version: ClassVar[int] = 1
    invoice_ids: list[str]
    confidence: float
    note: str = ""


def request(model: str) -> ProviderRequest:
    return ProviderRequest(
        model=model,
        system="You match bank payments to invoices.",
        messages=(Message("user", "Bank line: TECHMART PMT 1043"),),
        json_schema=Verdict.model_json_schema(),
        schema_name="Verdict",
        max_output_tokens=8192,
        timeout_s=60.0,
        effort="medium",
    )


Handler = Callable[[httpx2.Request], httpx2.Response]


def client(handler: Handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def capture(response: httpx2.Response) -> tuple[list[dict[str, Any]], Handler]:
    seen: list[dict[str, Any]] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(req.content))
        return response

    return seen, handler


# ---------------------------------------------------------------- Anthropic
def anthropic_message(stop_reason: str = "end_turn", text: str | None = ANSWER) -> httpx2.Response:
    content: list[dict[str, Any]] = [{"type": "thinking", "thinking": "", "signature": "s"}]
    if text is not None:
        content.append({"type": "text", "text": text})
    return httpx2.Response(
        200,
        headers={"request-id": "req_123"},
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 350,
                "output_tokens": 120,
                "cache_read_input_tokens": 1500,
                "cache_creation_input_tokens": 40,
            },
        },
    )


async def test_anthropic_sends_cached_system_effort_and_schema() -> None:
    seen, handler = capture(anthropic_message())
    provider = AnthropicProvider("k", max_retries=0, http_client=client(handler))
    response = await provider.complete(request("claude-sonnet-5-5"))

    [body] = seen
    assert body["model"] == "claude-sonnet-5-5" and body["max_tokens"] == 8192
    assert body["system"] == [
        {
            "type": "text",
            "text": "You match bank payments to invoices.",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert body["messages"] == [{"role": "user", "content": "Bank line: TECHMART PMT 1043"}]
    assert body["output_config"]["effort"] == "medium"
    fmt = body["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    assert set(fmt["schema"]["properties"]) == {"invoice_ids", "confidence", "note"}

    assert response.text == ANSWER and response.model == "claude-sonnet-5-5"
    assert response.usage == Usage(350, 120, 1500, 40)
    assert response.request_id == "req_123"


def anthropic_tool_use() -> httpx2.Response:
    return httpx2.Response(
        200,
        headers={"request-id": "req_9"},
        json={
            "id": "msg_2",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": [
                {"type": "thinking", "thinking": "", "signature": "sig"},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "get_invoice",
                    "input": {"invoice_ref": "INV-2026-0076"},
                },
            ],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "usage": {"input_tokens": 900, "output_tokens": 60},
        },
    )


async def test_anthropic_tool_turn_sends_strict_tools_and_the_transcript() -> None:
    """3.6: one tool turn. Strict tools, `tool_choice` left alone (forcing is a 400 on the
    5.5 models), the answer's schema, the conversation cached; the earlier assistant turn
    (its thinking block too) and the tool results go back exactly."""
    seen, handler = capture(anthropic_tool_use())
    provider = AnthropicProvider("k", max_retries=0, http_client=client(handler))
    earlier = AssistantTurn(
        (
            {"type": "thinking", "thinking": "", "signature": "s0"},
            {
                "type": "tool_use",
                "id": "toolu_0",
                "name": "find_clause",
                "input": {"question": "q"},
            },
        )
    )
    req = ToolTurnRequest(
        model="claude-sonnet-5-5",
        system="You prepare a recommendation.",
        first_user="The case: {}",
        transcript=(
            earlier,
            ToolResults((ToolResult("toolu_0", '{"results": []}'),)),
            UserNote("Reply again."),
        ),
        tools=(
            ToolSpec(
                "get_invoice",
                "Read one invoice.",
                {
                    "type": "object",
                    "properties": {"invoice_ref": {"type": "string"}},
                    "required": ["invoice_ref"],
                    "additionalProperties": False,
                },
            ),
        ),
        json_schema=Verdict.model_json_schema(),
        schema_name="Verdict",
        max_output_tokens=8192,
        timeout_s=60.0,
        effort="medium",
    )
    response = await provider.complete_turn(req)

    [body] = seen
    assert body["tools"][0]["strict"] is True and body["tools"][0]["name"] == "get_invoice"
    assert "tool_choice" not in body
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"]["format"]["type"] == "json_schema"
    messages = body["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "s0"}
    results = messages[2]["content"]
    assert results[0]["type"] == "tool_result" and results[0]["tool_use_id"] == "toolu_0"
    assert results[1] == {"type": "text", "text": "Reply again."}  # after the results

    turn = json.loads(response.text)
    assert turn["stop"] == "tool_use" and turn["text"] is None
    assert turn["blocks"][1]["name"] == "get_invoice"
    assert turn["blocks"][0]["signature"] == "sig"  # kept for the next turn
    assert response.usage == Usage(900, 60)


async def test_anthropic_tool_turn_final_answer_is_the_json_text() -> None:
    _, handler = capture(anthropic_message())
    provider = AnthropicProvider("k", max_retries=0, http_client=client(handler))
    req = ToolTurnRequest(
        model="claude-sonnet-5-5",
        system="s",
        first_user="u",
        transcript=(),
        tools=(),
        json_schema=Verdict.model_json_schema(),
        schema_name="Verdict",
        max_output_tokens=8192,
        timeout_s=60.0,
        effort="medium",
    )
    turn = json.loads((await provider.complete_turn(req)).text)
    assert (turn["stop"], turn["text"]) == ("final", ANSWER)


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (anthropic_message(stop_reason="refusal"), "declined"),
        (anthropic_message(stop_reason="max_tokens"), "cut at max_output_tokens"),
        (anthropic_message(text=None), "no text block"),
    ],
)
async def test_anthropic_unusable_answers_are_errors_not_retries(
    reply: httpx2.Response, message: str
) -> None:
    _, handler = capture(reply)
    provider = AnthropicProvider("k", max_retries=0, http_client=client(handler))
    with pytest.raises(ProviderError, match=message) as err:
        await provider.complete(request("claude-sonnet-5-5"))
    assert err.value.retryable is False


@pytest.mark.parametrize(
    ("status", "retryable"), [(429, True), (529, True), (500, True), (400, False), (401, False)]
)
async def test_anthropic_http_errors_say_whether_to_retry(status: int, retryable: bool) -> None:
    body = {"type": "error", "error": {"type": "x", "message": "nope"}}
    _, handler = capture(httpx2.Response(status, json=body))
    provider = AnthropicProvider("k", max_retries=0, http_client=client(handler))
    with pytest.raises(ProviderError, match=f"HTTP {status}") as err:
        await provider.complete(request("claude-sonnet-5-5"))
    assert err.value.retryable is retryable and err.value.provider == "anthropic"


async def test_anthropic_connection_failure_is_retryable() -> None:
    def handler(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=req)

    provider = AnthropicProvider("k", max_retries=0, http_client=client(handler))
    with pytest.raises(ProviderError, match="connection") as err:
        await provider.complete(request("claude-sonnet-5-5"))
    assert err.value.retryable is True


# ---------------------------------------------------------------- OpenAI
def openai_response(
    status: str = "completed", content: list[dict[str, Any]] | None = None
) -> httpx2.Response:
    parts = (
        content
        if content is not None
        else [{"type": "output_text", "text": ANSWER, "annotations": []}]
    )
    return httpx2.Response(
        200,
        headers={"x-request-id": "req_456"},
        json={
            "id": "resp_1",
            "object": "response",
            "created_at": 1763460000,
            "status": status,
            "incomplete_details": {"reason": "max_output_tokens"}
            if status == "incomplete"
            else None,
            "model": "gpt-5.4",
            "output": [
                {
                    "type": "message",
                    "id": "msg_1",
                    "status": "completed",
                    "role": "assistant",
                    "content": parts,
                }
            ],
            "usage": {
                "input_tokens": 2000,
                "input_tokens_details": {"cached_tokens": 1500},
                "output_tokens": 120,
                "output_tokens_details": {"reasoning_tokens": 40},
                "total_tokens": 2120,
            },
            "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [],
        },
    )


async def test_openai_sends_strict_schema_effort_and_no_storage() -> None:
    seen, handler = capture(openai_response())
    provider = OpenAIProvider("k", max_retries=0, http_client=client(handler))
    response = await provider.complete(request("gpt-5.4"))

    [body] = seen
    assert body["model"] == "gpt-5.4" and body["store"] is False
    assert body["instructions"] == "You match bank payments to invoices."
    assert body["input"] == [{"role": "user", "content": "Bank line: TECHMART PMT 1043"}]
    assert body["reasoning"] == {"effort": "medium"}
    assert body["max_output_tokens"] == 8192
    fmt = body["text"]["format"]
    assert (fmt["type"], fmt["name"], fmt["strict"]) == ("json_schema", "Verdict", True)
    assert fmt["schema"]["required"] == ["invoice_ids", "confidence", "note"]

    assert response.text == ANSWER and response.model == "gpt-5.4"
    # 2,000 input of which 1,500 cached: billed as 500 full price + 1,500 cached
    assert response.usage == Usage(500, 120, 1500, 0)


async def test_openai_incomplete_or_refused_answers_are_errors() -> None:
    _, handler = capture(openai_response(status="incomplete"))
    with pytest.raises(ProviderError, match="incomplete"):
        await OpenAIProvider("k", max_retries=0, http_client=client(handler)).complete(
            request("gpt-5.4")
        )
    _, handler = capture(openai_response(content=[{"type": "refusal", "refusal": "no"}]))
    with pytest.raises(ProviderError, match="declined") as err:
        await OpenAIProvider("k", max_retries=0, http_client=client(handler)).complete(
            request("gpt-5.4")
        )
    assert err.value.retryable is False


@pytest.mark.parametrize(("status", "retryable"), [(429, True), (503, True), (401, False)])
async def test_openai_http_errors_say_whether_to_retry(status: int, retryable: bool) -> None:
    body = {"error": {"message": "nope", "type": "x", "code": "insufficient_quota"}}
    _, handler = capture(httpx2.Response(status, json=body))
    provider = OpenAIProvider("k", max_retries=0, http_client=client(handler))
    with pytest.raises(ProviderError) as err:
        await provider.complete(request("gpt-5.4"))
    assert err.value.retryable is retryable and err.value.provider == "openai"


def test_strict_schema_closes_every_object_and_requires_every_field() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string", "default": "x"},
            "inner": {"$ref": "#/$defs/Inner"},
        },
        "$defs": {
            "Inner": {"type": "object", "properties": {"b": {"type": "integer"}}},
        },
    }
    out = strict_schema(schema)
    assert out["required"] == ["a", "inner"] and out["additionalProperties"] is False
    assert "default" not in out["properties"]["a"]
    inner = out["$defs"]["Inner"]
    assert inner["required"] == ["b"] and inner["additionalProperties"] is False
    assert "required" not in schema  # the input is not changed


# ---------------------------------------------------------------- registry
def test_unit_test_settings_never_carry_real_provider_keys() -> None:
    settings = make_settings()
    assert settings.anthropic_api_key is None and settings.openai_api_key is None


def test_only_providers_with_a_key_are_built() -> None:
    assert providers_from_settings(make_settings()) == {}
    built = providers_from_settings(make_settings(anthropic_api_key="a", openai_api_key="o"))
    assert set(built) == {"anthropic", "openai"}
    assert all(name == p.name for name, p in built.items())
