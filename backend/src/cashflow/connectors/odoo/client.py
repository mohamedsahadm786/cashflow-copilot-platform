"""A small client for Odoo's JSON-2 API (Odoo 19+; ADR-023).

    POST {url}/json/2/{model}/{method}
    Authorization: bearer <API key>       X-Odoo-Database: <db>
    body: {"ids": [...], "context": {...}, <named arguments>}

Each call is one transaction inside Odoo: it commits on success and is rolled back on error.
There are no positional arguments in JSON-2, only named ones.

Errors become our two connector errors. A response body can carry Odoo's traceback
(`debug`); it is never put into our messages or logs.
"""

from __future__ import annotations

from typing import Any

import httpx2

from cashflow.connectors.base import PermanentConnectorError, TransientConnectorError

TIMEOUT = httpx2.Timeout(30.0, connect=5.0)
_RETRYABLE = frozenset({408, 425, 429, 500, 502, 503, 504})


class OdooClient:
    def __init__(
        self,
        url: str,
        database: str,
        api_key: str,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx2.AsyncClient(
            base_url=url.rstrip("/") + "/json/2",
            headers={"Authorization": f"bearer {api_key}", "X-Odoo-Database": database},
            timeout=TIMEOUT,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(
        self,
        model: str,
        method: str,
        *,
        ids: list[int] | None = None,
        context: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        body: dict[str, Any] = dict(kwargs)
        if ids is not None:
            body["ids"] = ids
        if context is not None:
            body["context"] = context
        try:
            response = await self._http.post(f"/{model}/{method}", json=body)
        except httpx2.TimeoutException as exc:
            raise TransientConnectorError(f"Odoo {model}.{method}: timed out") from exc
        except httpx2.TransportError as exc:
            raise TransientConnectorError(
                f"Odoo {model}.{method}: can't connect ({type(exc).__name__})"
            ) from exc
        if response.status_code == 200:
            return response.json()
        name = _error_name(response)
        message = f"Odoo {model}.{method}: HTTP {response.status_code} {name}".rstrip()
        if response.status_code in _RETRYABLE:
            raise TransientConnectorError(message)
        raise PermanentConnectorError(message)

    async def search_read(
        self,
        model: str,
        domain: list[Any],
        fields: list[str],
        *,
        order: str | None = None,
        limit: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {"domain": domain, "fields": fields}
        if order:
            kwargs["order"] = order
        if limit:
            kwargs["limit"] = limit
        rows: list[dict[str, Any]] = await self.call(
            model, "search_read", context=context, **kwargs
        )
        return rows


def _error_name(response: httpx2.Response) -> str:
    """Only Odoo's exception class name (e.g. odoo.exceptions.AccessError), never the
    message or traceback, which can contain record data."""
    try:
        body = response.json()
    except ValueError:
        return ""
    name = body.get("name") if isinstance(body, dict) else None
    return str(name) if name else ""
