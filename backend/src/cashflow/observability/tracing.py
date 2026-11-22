"""OpenTelemetry for every process (phase 2.5; agreed with the user 22 Nov 2026).

    configure_tracing(settings, "api")        # once, at process start
    instrument_app(app) / instrument_engine(engine)

**Off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set**: tests and CI export nothing, and a
process without a collector pays nothing.

Where spans go (OTLP over HTTP, `/v1/traces`):
- **The OTLP endpoint** (Jaeger on the laptop, Compose `obs`; a collector in the cloud):
  every span, the whole path HTTP → DB → workflow → activity → LLM.
- **Langfuse Cloud, EU region** (only when `LANGFUSE_PUBLIC_KEY`/`_SECRET_KEY` are set):
  **LLM spans of `global`-tier tenants only**. Langfuse is outside the UAE, so a `uae_*`
  tenant's calls never leave their tier, not even as metadata (CLAUDE.md). UAE tiers get a
  self-hosted Langfuse in the cloud phase.

No span carries a prompt or an answer (`observability/genai.py`).

The trace also crosses the two places a request is handed over: Temporal (its
`TracingInterceptor`, via `temporal_interceptors()`) and the outbox (`traceparent` in the
event, `inject()` / `extract()`), so an approval and the workflow it wakes share one trace.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import context, propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from cashflow import __version__
from cashflow.config import Settings
from cashflow.db.enums import ResidencyTier
from cashflow.observability import genai

LANGFUSE_EU = "https://cloud.langfuse.com"
_configured: TracerProvider | None = None


def enabled(settings: Settings) -> bool:
    return bool(settings.otel_exporter_otlp_endpoint)


def _traces_url(base: str) -> str:
    base = base.rstrip("/")
    return base if base.endswith("/v1/traces") else f"{base}/v1/traces"


class LangfuseFilter(SpanProcessor):
    """Passes on only LLM spans of `global`-tier tenants (see the module docstring)."""

    def __init__(self, inner: SpanProcessor) -> None:
        self._inner = inner

    @staticmethod
    def wanted(span: ReadableSpan) -> bool:
        attributes = span.attributes or {}
        return (
            attributes.get(genai.OPERATION) == genai.CHAT
            and attributes.get(genai.TIER) == ResidencyTier.GLOBAL.value
        )

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        return

    def on_end(self, span: ReadableSpan) -> None:
        if self.wanted(span):
            self._inner.on_end(span)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._inner.force_flush(timeout_millis)


def langfuse_target(settings: Settings) -> tuple[str, dict[str, str]] | None:
    """Langfuse's OTLP endpoint and its Basic auth (public key : secret key), or None."""
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return None
    pair = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key.get_secret_value()}"
    host = (settings.langfuse_host or LANGFUSE_EU).rstrip("/")
    auth = {"Authorization": f"Basic {base64.b64encode(pair.encode()).decode()}"}
    return f"{host}/api/public/otel/v1/traces", auth


def langfuse_exporter(settings: Settings) -> OTLPSpanExporter | None:
    target = langfuse_target(settings)
    return None if target is None else OTLPSpanExporter(endpoint=target[0], headers=target[1])


def configure_tracing(settings: Settings, component: str) -> TracerProvider | None:
    """Install the process's tracer provider once. Returns None when tracing is off."""
    global _configured
    if _configured is not None or not enabled(settings):
        return _configured
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": f"cashflow-{component}",
                "service.version": __version__,
                "deployment.environment.name": settings.app_env.value,
            }
        )
    )
    endpoint = settings.otel_exporter_otlp_endpoint or ""
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=_traces_url(endpoint)))
    )
    if (exporter := langfuse_exporter(settings)) is not None:
        provider.add_span_processor(LangfuseFilter(BatchSpanProcessor(exporter)))
    trace.set_tracer_provider(provider)
    _configured = provider
    _instrument_http_clients()
    return provider


def shutdown_tracing() -> None:
    """Flush what's buffered (a worker stopping must not drop its last spans)."""
    if _configured is not None:
        _configured.shutdown()


def _instrument_http_clients() -> None:
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()  # the provider SDKs and the Odoo client use httpx


def instrument_app(app: Any) -> None:
    if _configured is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")


def instrument_engine(engine: Any) -> None:
    if _configured is None:
        return
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)


def temporal_interceptors() -> list[Any]:
    """Temporal's own OpenTelemetry interceptor: client → workflow → activity in one trace."""
    if _configured is None:
        return []
    from temporalio.contrib.opentelemetry import TracingInterceptor

    return [TracingInterceptor()]


# ------------------------------------------------------------------ across the outbox


def inject() -> dict[str, str]:
    """The current trace as W3C headers (`traceparent`), to store with an outbox event."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def extract(carrier: Mapping[str, str] | None) -> Context:
    """The trace an event was written in, so its consumer's span joins that trace."""
    return propagate.extract(dict(carrier or {}))


@contextmanager
def continued(
    name: str, carrier: Mapping[str, str] | None, attributes: Mapping[str, str]
) -> Iterator[trace.Span]:
    """A consumer's span, as a child of the trace the event was written in."""
    token = context.attach(extract(carrier))
    try:
        with trace.get_tracer("cashflow.events").start_as_current_span(
            name, kind=trace.SpanKind.CONSUMER, attributes=dict(attributes)
        ) as span:
            yield span
    finally:
        context.detach(token)


def current_trace_id() -> str | None:
    """The 32-hex trace id of the current span, for `llm_usage.trace_id` (None when off)."""
    span_context = trace.get_current_span().get_span_context()
    return format(span_context.trace_id, "032x") if span_context.is_valid else None
