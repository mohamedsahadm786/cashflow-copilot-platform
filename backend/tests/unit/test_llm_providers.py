"""The provider adapters against a fake HTTP server (httpx2.MockTransport): no network.

The real SDKs build and parse every request, so these tests catch a wrong parameter
name or a response field read from the wrong place, the bugs a hand-made fake would hide.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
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
from cashflow.llm.providers.openrouter import BASE_URL, OpenRouterProvider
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


# ---------------------------------------------------------------- OpenRouter (ADR-031)
OR_MODEL = "anthropic/claude-sonnet-5.5"
OR_ROUTING = {
    "only": ["anthropic"],
    "allow_fallbacks": False,
    "require_parameters": True,
    "data_collection": "deny",
}


def openrouter_completion(
    *,
    content: str | None = ANSWER,
    finish: str = "stop",
    native: str = "end_turn",
    tool_calls: list[dict[str, Any]] | None = None,
    upstream: str = "Anthropic",
    model: str = OR_MODEL,
) -> httpx2.Response:
    """The shape OpenRouter answered with on 2 Dec 2026 (the live smoke calls), trimmed."""
    message: dict[str, Any] = {"role": "assistant", "content": content, "refusal": None}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return httpx2.Response(
        200,
        json={
            "id": "gen-1764662400-abc",
            "object": "chat.completion",
            "created": 1764662400,
            "model": model,
            "provider": upstream,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "native_finish_reason": native,
                    "message": message,
                }
            ],
            "usage": {
                "prompt_tokens": 2051,  # includes the cached and the written tokens
                "completion_tokens": 247,
                "total_tokens": 2298,
                "cost": 0.0074805,
                "is_byok": False,
                "prompt_tokens_details": {"cached_tokens": 1500, "cache_write_tokens": 317},
                "completion_tokens_details": {"reasoning_tokens": 0},
            },
        },
    )


def openrouter(handler: Handler, retries: int = 0) -> OpenRouterProvider:
    return OpenRouterProvider("k", max_retries=retries, http_client=client(handler))


async def test_openrouter_pins_anthropic_denies_data_collection_and_sends_the_schema() -> None:
    urls: list[str] = []
    seen, inner = capture(openrouter_completion())

    def handler(req: httpx2.Request) -> httpx2.Response:
        urls.append(str(req.url))
        assert req.headers["authorization"] == "Bearer k"
        assert "http-referer" not in req.headers and "x-openrouter-title" not in req.headers
        return inner(req)

    response = await openrouter(handler).complete(request(OR_MODEL))

    assert urls == [f"{BASE_URL}/chat/completions"]
    [body] = seen
    assert body["provider"] == OR_ROUTING  # Anthropic or nothing; no data collection
    assert "zdr" not in body["provider"]  # ZDR excludes Anthropic's own endpoint (ADR-031)
    assert body["model"] == OR_MODEL and body["max_tokens"] == 8192
    assert body["reasoning"] == {"effort": "medium"}
    assert body["messages"] == [
        {
            "role": "system",
            "content": [
                {
                    "type": "text",
                    "text": "You match bank payments to invoices.",
                    "cache_control": {"type": "ephemeral"},
                }
            ],
        },
        {"role": "user", "content": "Bank line: TECHMART PMT 1043"},
    ]
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert (fmt["json_schema"]["name"], fmt["json_schema"]["strict"]) == ("Verdict", True)
    schema = fmt["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"invoice_ids", "confidence", "note"}

    assert response.text == ANSWER and response.model == OR_MODEL
    # 2,051 prompt tokens = 234 plain + 1,500 read + 317 written
    assert response.usage == Usage(234, 247, 1500, 317)
    assert response.cost_usd == Decimal("0.0074805")  # what OpenRouter charged
    assert response.request_id == "gen-1764662400-abc"


async def test_openrouter_names_a_dated_snapshot_by_the_catalog_id() -> None:
    _, handler = capture(openrouter_completion(model=OR_MODEL + "-20260928"))
    assert (await openrouter(handler).complete(request(OR_MODEL))).model == OR_MODEL


async def test_openrouter_without_a_reported_cost_leaves_pricing_to_the_catalog() -> None:
    body = json.loads(openrouter_completion().content)
    del body["usage"]["cost"]
    _, handler = capture(httpx2.Response(200, json=body))
    assert (await openrouter(handler).complete(request(OR_MODEL))).cost_usd is None


async def test_openrouter_answer_from_another_upstream_is_never_used() -> None:
    _, handler = capture(openrouter_completion(upstream="Amazon Bedrock"))
    with pytest.raises(ProviderError, match="not anthropic") as err:
        await openrouter(handler).complete(request(OR_MODEL))
    assert err.value.retryable is False


@pytest.mark.parametrize(
    ("reply", "message", "retryable", "refusal"),
    [
        (openrouter_completion(finish="length", native="max_tokens"), "cut at", False, False),
        (openrouter_completion(finish="stop", native="refusal"), "declined", False, True),
        (openrouter_completion(finish="content_filter"), "declined", False, True),
        (openrouter_completion(content=None), "no text", False, False),
        (openrouter_completion(finish="error"), "mid-answer", True, False),
        # a 200 whose body is an error: the upstream failed after accepting the request
        (
            httpx2.Response(200, json={"error": {"code": 502, "message": "upstream down"}}),
            "HTTP 502",
            True,
            False,
        ),
        (
            httpx2.Response(200, json={"error": {"code": 400, "message": "bad schema"}}),
            "HTTP 400",
            False,
            False,
        ),
        (httpx2.Response(200, json={"id": "gen-2", "choices": []}), "no choice", True, False),
    ],
)
async def test_openrouter_unusable_answers_map_to_our_error_types(
    reply: httpx2.Response, message: str, retryable: bool, refusal: bool
) -> None:
    _, handler = capture(reply)
    with pytest.raises(ProviderError, match=message) as err:
        await openrouter(handler).complete(request(OR_MODEL))
    assert (err.value.retryable, err.value.refusal) == (retryable, refusal)
    assert err.value.provider == "openrouter"


@pytest.mark.parametrize(
    ("status", "retryable", "attempts"),
    [
        (402, False, 1),  # no credit: permanent, never retried
        (401, False, 1),
        (400, False, 1),
        (403, False, 1),
        (429, True, 3),  # the SDK's 2 retries, then our retryable error
        (502, True, 3),
        (503, True, 3),
    ],
)
async def test_openrouter_http_errors_retry_only_when_it_can_help(
    status: int, retryable: bool, attempts: int
) -> None:
    calls: list[int] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        body = {"error": {"code": status, "message": "Insufficient credits", "metadata": {}}}
        return httpx2.Response(status, headers={"retry-after-ms": "1"}, json=body)

    with pytest.raises(ProviderError, match=f"HTTP {status}") as err:
        await openrouter(handler, retries=2).complete(request(OR_MODEL))
    assert err.value.retryable is retryable and err.value.provider == "openrouter"
    assert len(calls) == attempts


async def test_openrouter_timeout_is_a_retryable_connection_error() -> None:
    def handler(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=req)

    with pytest.raises(ProviderError, match="connection") as err:
        await openrouter(handler).complete(request(OR_MODEL))
    assert err.value.retryable is True


def or_turn_request(transcript: tuple[Any, ...] = ()) -> ToolTurnRequest:
    return ToolTurnRequest(
        model=OR_MODEL,
        system="You prepare a recommendation.",
        first_user="The case: {}",
        transcript=transcript,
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


async def test_openrouter_tool_turn_returns_anthropic_shaped_blocks() -> None:
    """3.6 via OpenRouter: strict function tools, the answer's schema, the conversation
    cached; the model's tool call comes back as an Anthropic `tool_use` block, so the
    gateway's fixture key and the agent read it the same whichever provider answered."""
    details = [{"type": "reasoning.text", "text": "", "signature": "sig", "index": 0}]
    call = {
        "id": "toolu_1",
        "type": "function",
        "function": {"name": "get_invoice", "arguments": '{"invoice_ref":"INV-2026-0076"}'},
    }
    reply = openrouter_completion(
        content=None, finish="tool_calls", native="tool_use", tool_calls=[call]
    )
    body = json.loads(reply.content)
    body["choices"][0]["message"]["reasoning_details"] = details
    seen, handler = capture(httpx2.Response(200, json=body))
    response = await openrouter(handler).complete_turn(or_turn_request())

    [sent] = seen
    assert sent["provider"] == OR_ROUTING and sent["cache_control"] == {"type": "ephemeral"}
    tool = sent["tools"][0]
    assert tool["type"] == "function" and tool["function"]["strict"] is True
    assert tool["function"]["name"] == "get_invoice" and "tool_choice" not in sent
    assert sent["response_format"]["json_schema"]["name"] == "Verdict"

    turn = json.loads(response.text)
    assert turn["stop"] == "tool_use" and turn["text"] is None
    assert turn["blocks"] == [
        {"type": "reasoning_details", "details": details},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "get_invoice",
            "input": {"invoice_ref": "INV-2026-0076"},
        },
    ]
    assert response.cost_usd == Decimal("0.0074805")


async def test_openrouter_tool_turn_sends_the_transcript_back_in_chat_shape() -> None:
    earlier = AssistantTurn(
        (
            {"type": "reasoning_details", "details": [{"type": "reasoning.text", "index": 0}]},
            {"type": "text", "text": "Looking."},
            {"type": "tool_use", "id": "toolu_0", "name": "get_invoice", "input": {"x": "é"}},
        )
    )
    results = ToolResults(
        (ToolResult("toolu_0", '{"ok": 1}'), ToolResult("toolu_9", '"no"', is_error=True))
    )
    seen, handler = capture(openrouter_completion())
    response = await openrouter(handler).complete_turn(
        or_turn_request((earlier, results, UserNote("Reply again.")))
    )

    [sent] = seen
    roles = [m["role"] for m in sent["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "tool", "user"]
    assistant = sent["messages"][2]
    assert assistant["content"] == "Looking."
    assert assistant["tool_calls"] == [
        {
            "id": "toolu_0",
            "type": "function",
            "function": {"name": "get_invoice", "arguments": '{"x": "é"}'},
        }
    ]
    assert assistant["reasoning_details"] == [{"type": "reasoning.text", "index": 0}]
    assert sent["messages"][3] == {
        "role": "tool",
        "tool_call_id": "toolu_0",
        "content": '{"ok": 1}',
    }
    assert sent["messages"][4]["content"] == 'ERROR: "no"'
    assert sent["messages"][5] == {"role": "user", "content": "Reply again."}

    turn = json.loads(response.text)
    assert (turn["stop"], turn["text"]) == ("final", ANSWER)
    assert turn["blocks"] == [{"type": "text", "text": ANSWER}]


async def test_openrouter_tool_call_with_broken_arguments_is_an_error() -> None:
    call = {"id": "t", "type": "function", "function": {"name": "get_invoice", "arguments": "{"}}
    reply = openrouter_completion(content=None, finish="tool_calls", tool_calls=[call])
    _, handler = capture(reply)
    with pytest.raises(ProviderError, match="not JSON") as err:
        await openrouter(handler).complete_turn(or_turn_request())
    assert err.value.retryable is False


# ---------------------------------------------------------------- registry
def test_unit_test_settings_never_carry_real_provider_keys() -> None:
    settings = make_settings()
    assert settings.anthropic_api_key is None and settings.openai_api_key is None
    assert settings.openrouter_api_key is None


def test_only_providers_with_a_key_are_built() -> None:
    assert providers_from_settings(make_settings()) == {}
    built = providers_from_settings(
        make_settings(anthropic_api_key="a", openai_api_key="o", openrouter_api_key="r")
    )
    assert set(built) == {"anthropic", "openai", "openrouter"}
    assert all(name == p.name for name, p in built.items())
