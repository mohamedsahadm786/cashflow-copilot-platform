"""JSON-lines logging (docs/BLUEPRINT.md section 18.2).

One line per event: `ts`, `level`, `msg`, `service`, the bound context fields (trace_id,
span_id, request_id, tenant_id, ...) and any `extra={...}` the caller passed.
Never pass passwords, tokens, secrets, email bodies or full account numbers in `extra`.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from typing import Any

from opentelemetry import trace

from cashflow.observability import context

_HANDLER_NAME = "cashflow-json"

# Attributes every LogRecord has; anything else on a record came from `extra=`.
# `color_message` is uvicorn's copy of the message with terminal colour codes.
_STANDARD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",
}


def _otel_ids() -> dict[str, str]:
    """The current OpenTelemetry span's ids, so a log line leads to its trace (2.5).
    They win over the context's own ids, which are random when tracing is off."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return {}
    return {
        "trace_id": format(span_context.trace_id, "032x"),
        "span_id": format(span_context.span_id, "016x"),
    }


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "ts": dt.datetime.fromtimestamp(record.created, tz=dt.UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "msg": record.getMessage(),
            "service": self.service,
            "logger": record.name,
            **context.current(),
            **_otel_ids(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and key not in line:
                line[key] = value
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str, ensure_ascii=False)


def configure_logging(level: str, service: str) -> None:
    """Send every logger (ours, uvicorn's, SQLAlchemy's) through one JSON handler on stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    handler.set_name(_HANDLER_NAME)
    root = logging.getLogger()
    # Replace only our own handler (calling this twice must not double every line) and keep
    # any others, such as pytest's log capture.
    root.handlers[:] = [h for h in root.handlers if h.get_name() != _HANDLER_NAME] + [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
    # Our middleware writes one access line per request (with trace_id and without the
    # query string, which can carry tokens), so uvicorn's own access log is redundant.
    logging.getLogger("uvicorn.access").disabled = True
