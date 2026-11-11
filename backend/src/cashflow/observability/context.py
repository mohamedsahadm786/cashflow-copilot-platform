"""Per-request (or per-job) fields that every log line carries.

A `ContextVar` is like a global variable that is private to one asyncio task, so two
requests running at the same time never see each other's trace_id or tenant_id.
The request middleware binds trace_id / span_id / request_id; tenancy (phase 1.3) and auth
(phase 1.4) add tenant_id and user_id; workers add workflow_id and event_id.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

_fields: ContextVar[Mapping[str, str]] = ContextVar("log_fields", default=MappingProxyType({}))


def current() -> Mapping[str, str]:
    return _fields.get()


@contextmanager
def bound(**fields: str) -> Iterator[None]:
    """Add fields for the duration of a block; the previous fields come back afterwards."""
    token = _fields.set(MappingProxyType({**_fields.get(), **fields}))
    try:
        yield
    finally:
        _fields.reset(token)


def new_trace_id() -> str:
    """32 lowercase hex characters, the W3C Trace Context format (OpenTelemetry uses it too)."""
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)
