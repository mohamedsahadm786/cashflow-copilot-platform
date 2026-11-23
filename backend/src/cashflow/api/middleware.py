"""Request context: trace_id, request ID, one access-log line, and the last-resort 500.

Written as plain ASGI middleware rather than Starlette's `BaseHTTPMiddleware`: it doesn't
buffer streamed responses (SSE comes in phase 2) and the ContextVars it sets are visible to
the route code.

- trace_id: taken from an incoming W3C `traceparent` header when it's valid, so one trace
  can span services; otherwise a new one. With tracing on (2.5), the OpenTelemetry server span's
  id wins, so the problem+json body, every log line and the trace in Jaeger share one id.
- X-Request-ID: accepted from the caller only if it's short and plain (it ends up in logs,
  so arbitrary text would allow log injection); otherwise a new one. Echoed on the response.
- Unhandled exceptions: logged with the stack trace, answered with a bare problem+json 500.
  The client never sees the exception.
"""

from __future__ import annotations

import logging
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cashflow.api.problems import problem_response
from cashflow.observability import context, tracing

log = logging.getLogger("cashflow.access")

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return str(value.decode("latin-1"))
    return None


def trace_id_from(traceparent: str | None) -> str | None:
    if traceparent and (m := _TRACEPARENT.match(traceparent.strip().lower())):
        trace_id = m.group(1)
        if trace_id != "0" * 32:  # all zeros is invalid in the W3C spec
            return trace_id
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = (
            tracing.current_trace_id()  # the OTel server span's, when tracing is on (2.5)
            or trace_id_from(_header(scope, b"traceparent"))
            or context.new_trace_id()
        )
        incoming = _header(scope, b"x-request-id")
        request_id = incoming if incoming and _SAFE_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        status = 500
        started = False

        async def send_with_id(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                headers = [*message.get("headers", []), (b"x-request-id", request_id.encode())]
                # RateLimit-* headers left by the rate-limit dependency (request.state lives
                # in scope["state"]). Added here so they also reach responses that a route
                # built itself, which never see an injected Response.
                present = {name.lower() for name, _ in headers}
                extra: dict[str, str] = scope.get("state", {}).get("rate_limit_headers", {})
                headers += [
                    (k.lower().encode(), v.encode())
                    for k, v in extra.items()
                    if k.lower().encode() not in present
                ]
                message["headers"] = headers
            await send(message)

        begin = time.perf_counter()
        with context.bound(trace_id=trace_id, span_id=context.new_span_id(), request_id=request_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception:
                log.exception("unhandled error")
                if not started:
                    await problem_response(500)(scope, receive, send_with_id)
            finally:
                log.info(
                    "request",
                    extra={
                        "method": scope["method"],
                        "path": scope["path"],  # never the query string: it can hold tokens
                        "status": status,
                        "duration_ms": round((time.perf_counter() - begin) * 1000, 1),
                    },
                )
