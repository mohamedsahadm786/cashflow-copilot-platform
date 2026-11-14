"""How the Odoo JSON-2 client talks and fails, with a fake transport (no Odoo needed)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx2
import pytest

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError
from cashflow.connectors.odoo.client import OdooClient

Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler) -> OdooClient:
    return OdooClient(
        "http://odoo.test/", "rimalcrest", "secret-key", transport=httpx2.MockTransport(handler)
    )


async def test_request_shape() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=[{"id": 1}])

    client = _client(handler)
    await client.call("res.partner", "read", ids=[1], context={"lang": "en_US"}, fields=["name"])
    await client.aclose()
    (r,) = seen
    assert (r.method, str(r.url)) == ("POST", "http://odoo.test/json/2/res.partner/read")
    assert r.headers["authorization"] == "bearer secret-key"
    assert r.headers["x-odoo-database"] == "rimalcrest"
    assert json.loads(r.content) == {"ids": [1], "context": {"lang": "en_US"}, "fields": ["name"]}


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_retryable_statuses_are_transient(status: int) -> None:
    client = _client(
        lambda _: httpx2.Response(status, json={"name": "werkzeug.ServiceUnavailable"})
    )
    with pytest.raises(TransientConnectorError, match=str(status)):
        await client.call("res.partner", "search", domain=[])
    await client.aclose()


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
async def test_other_errors_are_permanent_and_leak_nothing(status: int) -> None:
    body = {
        "name": "odoo.exceptions.AccessError",
        "message": "You are not allowed to read Al Noor Medical's invoice INV-2026-0042",
        "debug": "Traceback (most recent call last): ... password=hunter2",
    }
    client = _client(lambda _: httpx2.Response(status, json=body))
    with pytest.raises(PermanentConnectorError) as info:
        await client.call("account.move", "read", ids=[42])
    await client.aclose()
    text = str(info.value)
    assert "odoo.exceptions.AccessError" in text
    assert "Al Noor" not in text and "Traceback" not in text and "hunter2" not in text


async def test_timeouts_and_refused_connections_are_transient() -> None:
    def timeout(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    def refused(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    for handler, words in ((timeout, "timed out"), (refused, "can't connect")):
        client = _client(handler)
        with pytest.raises(TransientConnectorError, match=words):
            await client.call("res.users", "context_get")
        await client.aclose()


async def test_non_json_error_body() -> None:
    client = _client(lambda _: httpx2.Response(502, text="<html>Bad Gateway</html>"))
    with pytest.raises(TransientConnectorError, match="502"):
        await client.call("res.users", "context_get")
    await client.aclose()
