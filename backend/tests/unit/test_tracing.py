"""Phase 2.5: the LLM span (GenAI attributes, never the text), the trace across the outbox,
and what may go to Langfuse. Spans are captured in memory; nothing is exported."""

from __future__ import annotations

import base64
import json
import logging
import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import anthropic
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.db.enums import LlmMode, LlmTask
from cashflow.events import contracts
from cashflow.events.outbox import TRACE_KEY, add_event
from cashflow.llm.offline import offline_gateway
from cashflow.llm.providers import anthropic as anthropic_provider
from cashflow.llm.schemas import BankReferenceFacts
from cashflow.llm.types import CallContext, FixtureMissing, PromptRef
from cashflow.observability import context, genai, tracing
from cashflow.observability.logs import JsonFormatter
from cashflow.workflows import policies as p
from cashflow.workflows.mail import (
    EmailIngest,
    MailboxSync,
    email_workflow_id,
    mailsync_workflow_id,
)
from cashflow.workflows.runner import TemporalMailSyncStarter
from cashflow.workflows.types import (
    ClassifiedEmail,
    EmailRef,
    EmailToClassify,
    FetchedEmail,
    MailCursor,
    MailPage,
    MailSyncRef,
)
from tests.conftest import make_settings

EXPORTER = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
trace.set_tracer_provider(_provider)  # this module owns the process's provider in tests

TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-00000000a11e")
REFERENCE = "BULK PYMT AL NOOR MEDICAL SUPPLIES INV-2026-0081 INV-2026-0082"


@pytest.fixture(autouse=True)
def _clear() -> None:
    EXPORTER.clear()


async def _smoke_call(**overrides: Any) -> Any:
    """The 2.1b smoke recording, replayed: a real Haiku answer, no network."""
    gateway, usage = offline_gateway(LlmMode.REPLAY, {}, Decimal(1))
    result = await gateway.complete(
        task=LlmTask.EXTRACT,
        tenant_id=TENANT,
        prompt=overrides.get("prompt", PromptRef("bank_reference", 1)),
        variables={"pattern": r"INV-\d{4}-\d{4}", "reference": REFERENCE},
        schema=BankReferenceFacts,
        ctx=CallContext(workflow_id="llm-smoke", quarantined=True),
    )
    return result, usage


async def test_every_llm_call_is_one_span_with_the_genai_attributes() -> None:
    _, usage = await _smoke_call()
    [span] = EXPORTER.get_finished_spans()
    assert span.name == "chat claude-haiku-5-5"  # "{operation} {model}"
    assert span.kind is SpanKind.CLIENT
    a = span.attributes or {}
    assert a[genai.OPERATION] == "chat"
    assert (a[genai.PROVIDER], a[genai.REQUEST_MODEL]) == ("anthropic", "claude-haiku-5-5")
    # input_tokens includes the cached ones (the spec's SHOULD): 100 fresh + 1,711 written.
    assert (a[genai.INPUT_TOKENS], a[genai.OUTPUT_TOKENS], a[genai.CACHE_WRITE]) == (1811, 77, 1711)
    assert a[genai.TENANT] == str(TENANT) and a[genai.TIER] == "global"
    assert (a[genai.PROMPT], a[genai.MODE], a[genai.QUARANTINED]) == (
        "bank_reference@v1",
        "replay",
        True,
    )
    assert a[genai.STATUS] == "ok" and span.status.status_code is not StatusCode.ERROR
    # The usage row and the span point at each other.
    [row] = usage.rows
    assert row.trace_id == format(span.context.trace_id, "032x")


async def test_no_prompt_or_answer_text_is_ever_on_the_span() -> None:
    await _smoke_call()
    [span] = EXPORTER.get_finished_spans()
    values = " ".join(str(v) for v in (span.attributes or {}).values())
    for secret_ish in ("AL NOOR", "INV-2026-0081", "BULK PYMT"):
        assert secret_ish not in values
    assert not span.events  # no prompt/completion events either


async def test_a_failed_call_ends_its_span_as_an_error() -> None:
    with pytest.raises(FixtureMissing):
        await _smoke_call(prompt=PromptRef("bank_reference", 2))  # no such recording
    [span] = EXPORTER.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert any(e.name == "exception" for e in span.events)  # the error class, not data


# ------------------------------------------------------------------ across the outbox


class _Session:
    def __init__(self) -> None:
        self.rows: list[Any] = []

    def add(self, row: Any) -> None:
        self.rows.append(row)

    async def flush(self) -> None:
        return


async def test_an_event_carries_the_trace_and_its_consumer_continues_it() -> None:
    tracer = trace.get_tracer("test")
    session = _Session()
    with tracer.start_as_current_span("POST /approve") as request_span:
        await add_event(
            session,  # type: ignore[arg-type]
            tenant_id=TENANT,
            event_type="ar.payment.applied",
            aggregate_type="invoice",
            aggregate_id=uuid.uuid4(),
            payload=contracts.schema("ar.payment.applied")["examples"][0] | {"amount": "78500.00"},
        )
    [row] = session.rows
    carrier = row.payload[TRACE_KEY]
    request = request_span.get_span_context()
    assert carrier["traceparent"].split("-")[1] == format(request.trace_id, "032x")
    assert row.payload["amount"] == "78500.00"

    # Later, in the bus process, with no span of its own: the consumer joins that trace.
    with tracing.continued("consume ar.payment.applied", carrier, {"cashflow.consumer": "x"}):
        pass
    consumer = next(s for s in EXPORTER.get_finished_spans() if s.name.startswith("consume"))
    assert consumer.context.trace_id == request.trace_id
    assert consumer.parent is not None and consumer.parent.span_id == request.span_id
    assert consumer.kind is SpanKind.CONSUMER


LINE = contracts.schema("ar.bank_line.received")["examples"][0]


async def test_no_trace_means_no_reserved_key_in_the_payload() -> None:
    session = _Session()
    await add_event(
        session,  # type: ignore[arg-type]
        tenant_id=TENANT,
        event_type="ar.bank_line.received",
        aggregate_type="bank_statement",
        aggregate_id=uuid.uuid4(),
        payload=LINE,
    )
    assert session.rows[0].payload == LINE


# ------------------------------------------------------------------ what Langfuse may see


def _span(name: str, attributes: dict[str, Any]) -> Any:
    tracer = _provider.get_tracer("test")
    with tracer.start_as_current_span(name, attributes=attributes) as span:
        return span


@pytest.mark.parametrize(
    ("attributes", "sent"),
    [
        ({genai.OPERATION: "chat", genai.TIER: "global"}, True),
        ({genai.OPERATION: "chat", genai.TIER: "uae_managed"}, False),  # never leaves its tier
        ({genai.OPERATION: "chat", genai.TIER: "uae_selfhosted"}, False),
        ({"http.route": "/api/v1/bank-lines", genai.TIER: "global"}, False),  # not an LLM call
    ],
)
def test_langfuse_gets_only_global_tier_llm_spans(attributes: dict[str, Any], sent: bool) -> None:
    assert tracing.LangfuseFilter.wanted(_span("x", attributes)) is sent


def test_langfuse_is_off_without_keys_and_uses_the_eu_region_by_default() -> None:
    assert tracing.langfuse_exporter(make_settings()) is None
    settings = make_settings(
        langfuse_public_key="pk-lf-test", langfuse_secret_key=SecretStr("sk-lf-test")
    )
    target = tracing.langfuse_target(settings)
    assert target is not None
    endpoint, headers = target
    assert endpoint == "https://cloud.langfuse.com/api/public/otel/v1/traces"
    token = headers["Authorization"].removeprefix("Basic ")
    assert base64.b64decode(token) == b"pk-lf-test:sk-lf-test"
    assert tracing.langfuse_exporter(settings) is not None


def test_tracing_is_off_without_an_endpoint() -> None:
    settings = make_settings(otel_exporter_otlp_endpoint=None)
    assert not tracing.enabled(settings)
    assert tracing.configure_tracing(settings, "api") is None
    assert tracing.temporal_interceptors() == []


def test_the_traces_url_is_completed_once() -> None:
    assert tracing._traces_url("http://localhost:4318") == "http://localhost:4318/v1/traces"
    assert tracing._traces_url("http://c:4318/v1/traces/") == "http://c:4318/v1/traces"


# ------------------------------------------------------------------ across Temporal


@activity.defn(name="trace_probe")
async def _probe() -> str:
    return format(trace.get_current_span().get_span_context().trace_id, "032x")


@workflow.defn(name="TraceProbe", sandboxed=False)
class _ProbeWorkflow:
    @workflow.run
    async def run(self) -> str:
        return await workflow.execute_activity(_probe, start_to_close_timeout=timedelta(seconds=10))


async def test_the_trace_crosses_temporal_from_the_request_to_the_activity() -> None:
    """Temporal's TracingInterceptor (what `temporal_interceptors()` installs when tracing is
    on): the activity runs inside the trace of the request that started the workflow."""
    async with await WorkflowEnvironment.start_time_skipping() as env:
        config = env.client.config()
        config["interceptors"] = [TracingInterceptor()]
        client = Client(**config)
        async with Worker(
            client, task_queue="trace", workflows=[_ProbeWorkflow], activities=[_probe]
        ):
            with trace.get_tracer("test").start_as_current_span("POST /bank-statements") as req:
                seen = await client.execute_workflow(
                    _ProbeWorkflow.run, id=f"trace-{uuid.uuid4()}", task_queue="trace"
                )
    assert seen == format(req.get_span_context().trace_id, "032x")


# ------------------------------------------------- 3.10: from a Gmail push to the AI worker
MAIL_SEEN: dict[str, str] = {}


def _trace_id() -> str:
    return format(trace.get_current_span().get_span_context().trace_id, "032x")


@activity.defn(name="mail_list_new")
async def _list(ref: MailSyncRef) -> MailPage:
    MAIL_SEEN["mail_list_new"] = _trace_id()
    return MailPage(["m-1"], "1001", False)


@activity.defn(name="mail_save_cursor")
async def _save(cursor: MailCursor) -> None:
    return None


@activity.defn(name="fetch_email")
async def _fetch(ref: EmailRef) -> FetchedEmail:
    MAIL_SEEN["fetch_email"] = _trace_id()
    return FetchedEmail(str(uuid.UUID(int=7)), "stored")


@activity.defn(name="classify_email")
async def _classify(ref: EmailToClassify) -> ClassifiedEmail:
    MAIL_SEEN["classify_email"] = _trace_id()  # the AI worker's activity
    return ClassifiedEmail(ref.email_id, "classified", "other", "en")


async def test_a_gmail_push_and_the_ai_step_it_causes_share_one_trace() -> None:
    """The webhook's signal-with-start (`TemporalMailSyncStarter`) → `MailboxSync` → its
    abandoned `EmailIngest` child → the `llm` queue's activity: one trace, so Jaeger shows the
    push next to the model call it caused (3.10, Demo 3's trace)."""
    MAIL_SEEN.clear()
    t, c = str(uuid.UUID(int=3)), str(uuid.UUID(int=4))
    async with await WorkflowEnvironment.start_time_skipping() as env:
        config = env.client.config()
        config["interceptors"] = [TracingInterceptor()]
        traced = Client(**config)
        async with (
            Worker(traced, task_queue=p.WF_QUEUE, workflows=[MailboxSync, EmailIngest]),
            Worker(traced, task_queue=p.IO_QUEUE, activities=[_list, _save, _fetch]),
            Worker(traced, task_queue=p.LLM_QUEUE, activities=[_classify]),
        ):
            with trace.get_tracer("test").start_as_current_span("POST /webhooks/gmail") as req:
                await TemporalMailSyncStarter(traced).changed(uuid.UUID(t), uuid.UUID(c), "1001")
            await traced.get_workflow_handle(mailsync_workflow_id(t, c)).result()
            await traced.get_workflow_handle(email_workflow_id(t, c, "m-1")).result(
                rpc_timeout=timedelta(seconds=30)
            )
    expected = format(req.get_span_context().trace_id, "032x")
    assert int(expected, 16) != 0
    assert dict.fromkeys(("mail_list_new", "fetch_email", "classify_email"), expected) == MAIL_SEEN


# ------------------------------------------------------------ 2.5c: found by the live proof


async def test_langfuse_gets_our_cost_and_the_cache_tokens_not_its_own_price() -> None:
    _, usage = await _smoke_call()
    [span] = EXPORTER.get_finished_spans()
    a = span.attributes or {}
    [row] = usage.rows
    assert json.loads(str(a[genai.LANGFUSE_COST])) == {"total": float(row.cost_usd)}
    assert json.loads(str(a[genai.LANGFUSE_USAGE])) == {
        "input": 100,
        "output": 77,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 1711,
    }


def test_sqlalchemy_2_1_statements_become_spans(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tracing, "_configured", _provider)
    engine = create_engine("sqlite://")
    tracing.instrument_engine(SimpleNamespace(sync_engine=engine))
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    finally:
        engine.dispose()  # else the pooled SQLite connection is reported by a later test
    names = [span.name for span in EXPORTER.get_finished_spans()]
    assert "SELECT" in names or any(n.startswith("SELECT") for n in names), names


def test_a_log_line_carries_the_open_telemetry_trace_id() -> None:
    formatter = JsonFormatter("api")
    record = logging.makeLogRecord({"msg": "hello", "levelno": 20, "levelname": "INFO"})
    with (
        trace.get_tracer("test").start_as_current_span("request") as span,
        context.bound(trace_id="0" * 31 + "1", span_id="0" * 15 + "1", request_id="r"),
    ):
        line = json.loads(formatter.format(record))
    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert line["span_id"] == format(span.get_span_context().span_id, "016x")
    assert line["request_id"] == "r"
    # Outside any span (tracing off), the context's own ids stay.
    with context.bound(trace_id="ab" * 16, span_id="cd" * 8, request_id="r"):
        assert json.loads(formatter.format(record))["trace_id"] == "ab" * 16


def test_the_anthropic_sdk_never_traces_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    """One GenAI span per call (ours), and no SDK "content" mode that would put prompts on spans."""
    seen: dict[str, Any] = {}

    def fake_client(**kwargs: Any) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(anthropic, "AsyncAnthropic", fake_client)
    anthropic_provider.AnthropicProvider("sk-test")
    assert seen["open_telemetry"] is False
