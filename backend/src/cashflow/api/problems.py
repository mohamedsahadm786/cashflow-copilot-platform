"""Every error leaves the API as RFC 9457 problem+json (docs/BLUEPRINT.md section 18.1).

    {"type": "https://cashflow.ae/errors/approval-limit", "title": "...", "status": 403,
     "detail": "...", "trace_id": "4bf9..."}

Rules: never leak SQL, stack traces, request bodies or other tenants' data. Plain HTTP
errors (404, 405, ...) use `"type": "about:blank"` and the standard reason phrase as the
title, as the RFC recommends. Domain errors raise `ProblemError` with their own type.
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from cashflow.observability import context
from cashflow.ratelimit import RateLimitedError

PROBLEM_MEDIA_TYPE = "application/problem+json"
ERROR_TYPE_BASE = "https://cashflow.ae/errors/"


class ProblemError(Exception):
    """A domain error with its own problem type, e.g. `ProblemError("approval-limit", ...)`."""

    def __init__(
        self,
        slug: str,
        title: str,
        status: int,
        detail: str | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(title)
        self.slug, self.title, self.status, self.detail = slug, title, status, detail
        self.headers = dict(headers or {})  # e.g. Retry-After, WWW-Authenticate
        self.extra = extra


def problem_response(
    status: int,
    *,
    title: str | None = None,
    detail: str | None = None,
    type_: str = "about:blank",
    headers: Mapping[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": type_,
        "title": title or HTTPStatus(status).phrase,
        "status": status,
    }
    if detail:
        body["detail"] = detail
    body.update(extra)
    if trace_id := context.current().get("trace_id"):
        body["trace_id"] = trace_id
    return JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA_TYPE, headers=headers)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    err = cast(StarletteHTTPException, exc)
    detail: str | None = err.detail if isinstance(err.detail, str) else None
    if detail == HTTPStatus(err.status_code).phrase:
        detail = None  # Starlette repeats the title as the detail; drop the noise
    return problem_response(err.status_code, detail=detail, headers=err.headers)


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    err = cast(RequestValidationError, exc)
    # Only where and why. The rejected input itself is left out: it may be a password.
    errors = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in err.errors()]
    return problem_response(
        422,
        title="Request validation failed",
        type_=ERROR_TYPE_BASE + "validation",
        errors=errors,
    )


async def _problem_error(request: Request, exc: Exception) -> JSONResponse:
    err = cast(ProblemError, exc)
    return problem_response(
        err.status,
        title=err.title,
        detail=err.detail,
        type_=ERROR_TYPE_BASE + err.slug,
        headers=err.headers,
        **err.extra,
    )


async def _rate_limited(request: Request, exc: Exception) -> JSONResponse:
    decision = cast(RateLimitedError, exc).decision
    return problem_response(
        429,
        title="Too many requests",
        type_=ERROR_TYPE_BASE + "rate-limited",
        headers={"Retry-After": str(decision.retry_after), **decision.headers()},
    )


# Starlette types every handler as (Request, Exception); each is registered for one class only.
def install_problem_handlers(app: FastAPI) -> None:
    """Unexpected exceptions (500) are handled by RequestContextMiddleware, not here."""
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(ProblemError, _problem_error)
    app.add_exception_handler(RateLimitedError, _rate_limited)
