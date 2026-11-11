"""problem+json for every error, trace and request IDs on every response, no leaks."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from cashflow.api.problems import ProblemError
from cashflow.config import Settings
from cashflow.main import create_app
from cashflow.observability import context

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"


class Login(BaseModel):
    email: str
    password: str
    remember_days: int


def _app_with_test_routes(settings: Settings) -> FastAPI:
    app = create_app(settings, readiness_checks={})

    @app.post("/_test/login")
    async def login(body: Login) -> dict[str, str]:
        return {"email": body.email}

    @app.get("/_test/limit")
    async def limit() -> None:
        raise ProblemError(
            "approval-limit",
            "Amount above your approval limit",
            403,
            "78,500.00 AED > 25,000.00 AED for analyst",
        )

    @app.get("/_test/crash")
    async def crash() -> None:
        raise RuntimeError("SELECT * FROM invoices WHERE tenant_id = 'other-tenant'")

    @app.get("/_test/trace")
    async def trace(delay: float = 0) -> dict[str, str]:
        await asyncio.sleep(delay)  # let other requests run in between
        return dict(context.current())

    return app


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return _app_with_test_routes(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def _problem(r: httpx.Response, status: int) -> dict[str, Any]:
    assert r.status_code == status
    assert r.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = r.json()
    assert body["status"] == status
    assert len(body["trace_id"]) == 32
    return body


# ------------------------------------------------------------------ error format
def test_unknown_route_is_a_plain_404_problem(client: TestClient) -> None:
    body = _problem(client.get("/nope"), 404)
    assert body["type"] == "about:blank"
    assert body["title"] == "Not Found"
    assert "detail" not in body


def test_wrong_method_is_a_405_problem(client: TestClient) -> None:
    assert _problem(client.delete("/healthz"), 405)["title"] == "Method Not Allowed"


def test_domain_error_has_its_own_type(client: TestClient) -> None:
    body = _problem(client.get("/_test/limit"), 403)
    assert body["type"] == "https://cashflow.ae/errors/approval-limit"
    assert body["detail"] == "78,500.00 AED > 25,000.00 AED for analyst"


def test_validation_error_says_where_but_never_echoes_the_input(client: TestClient) -> None:
    r = client.post(
        "/_test/login",
        json={"email": "a@b.example", "password": "hunter2-secret", "remember_days": "many"},
    )
    body = _problem(r, 422)
    assert body["type"] == "https://cashflow.ae/errors/validation"
    assert body["errors"][0]["loc"] == ["body", "remember_days"]
    assert "hunter2-secret" not in r.text
    assert "many" not in r.text


def test_crash_is_a_bare_500_without_internals(
    client: TestClient, json_logs: list[dict[str, Any]]
) -> None:
    r = client.get("/_test/crash")
    body = _problem(r, 500)
    assert body == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
        "trace_id": body["trace_id"],
    }
    assert "SELECT" not in r.text
    assert r.headers["x-request-id"]
    # ...but the log has the full story, under the same trace_id.
    crash = next(line for line in json_logs if line["msg"] == "unhandled error")
    assert crash["trace_id"] == body["trace_id"]
    assert "RuntimeError" in crash["exc"]


# ------------------------------------------------------------------ trace and request IDs
def test_valid_traceparent_continues_the_callers_trace(client: TestClient) -> None:
    r = client.get("/_test/trace", headers={"traceparent": f"00-{TRACE}-00f067aa0ba902b7-01"})
    assert r.json()["trace_id"] == TRACE


@pytest.mark.parametrize(
    "header",
    ["garbage", f"00-{TRACE}-short-01", "00-" + "0" * 32 + "-00f067aa0ba902b7-01"],
)
def test_invalid_traceparent_starts_a_new_trace(client: TestClient, header: str) -> None:
    trace_id = client.get("/_test/trace", headers={"traceparent": header}).json()["trace_id"]
    assert len(trace_id) == 32
    assert trace_id not in (TRACE, "0" * 32)


def test_safe_request_id_is_echoed(client: TestClient) -> None:
    r = client.get("/healthz", headers={"x-request-id": "lb-7f3a.42_x"})
    assert r.headers["x-request-id"] == "lb-7f3a.42_x"


def test_unsafe_request_id_is_replaced(client: TestClient) -> None:
    r = client.get("/healthz", headers={"x-request-id": 'x" level="CRITICAL'})
    assert r.headers["x-request-id"] != 'x" level="CRITICAL'
    assert len(r.headers["x-request-id"]) == 32


async def test_concurrent_requests_never_mix_their_context(app: FastAPI) -> None:
    """100 requests in flight at once; each must see only its own trace_id."""
    traces = [f"{i:032x}" for i in range(1, 101)]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as ac:
        responses = await asyncio.gather(
            *(
                ac.get(
                    "/_test/trace",
                    params={"delay": (i % 5) / 100},
                    headers={"traceparent": f"00-{t}-00f067aa0ba902b7-01"},
                )
                for i, t in enumerate(traces)
            )
        )
    assert [r.json()["trace_id"] for r in responses] == traces


def test_one_access_line_per_request_without_the_query_string(
    client: TestClient, json_logs: list[dict[str, Any]]
) -> None:
    client.get("/healthz?token=abc-secret", headers={"x-request-id": "req-1"})
    access = [line for line in json_logs if line["msg"] == "request"]
    assert len(access) == 1
    line = access[0]
    assert line["path"] == "/healthz"
    assert line["status"] == 200
    assert line["request_id"] == "req-1"
    assert line["service"] == "api"
    assert isinstance(line["duration_ms"], float)
    assert "abc-secret" not in str(line)
