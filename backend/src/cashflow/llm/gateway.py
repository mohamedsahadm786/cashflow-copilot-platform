"""The LLM gateway: the ONLY entry point to a language model (docs/BLUEPRINT.md section 13).

`complete()` runs the steps of section 13.2 in order:

    1. tenant policy     tier + daily budget (cached 60 s); a suspended tenant stops here
    2. model class       task → small / mid (models.toml)
    3. provider          the tier's providers in order, skipping any whose circuit breaker
                         is open (breaker.py); a retryable failure moves on to the next one
                         IN THE SAME TIER; never one from another tier. Nobody left →
                         ProviderUnavailable (the workflow retries later)
    4. budget            reserve the worst-case cost (budget.py), settle the real cost after
    5. prompt            the versioned file, rendered with the variables (prompts.py)
    6. answer            live: call · record: call + save · replay: read the saved answer
    7. validate          parse into the schema; on failure ONE repair (the errors go back
                         to the model); still invalid → SchemaError, a human reviews it
    8. record            one `llm_usage` row per call, whatever the outcome

The prompt is rendered before the budget step (a bad prompt is a bug, not spend). Steps
6-7 make at most two model calls, each reserved and settled on its own. Tracing (OTel GenAI
spans + Langfuse) joins step 8 in phase 2.5.

`embed()` (3.4) turns texts into vectors with the deployment's one embedding model
(`models.toml [embedding]`): tenant policy (a suspended tenant stops) → the model's query or
document prefix → live: the local model · record: the model + one saved vector per text ·
replay: the saved vectors → one `llm_usage` row (task `embed`, $0). The local model runs in
this process, so the text stays in the tenant's tier whatever the tier; there is no budget
or breaker step (nothing is paid, and no remote provider to fail over from).

`complete_turn()` (3.6) is one turn of a **tool loop** (the dispute agent, ADR-026): the same
steps 1-8 for one model call that may answer with tool calls instead of the final JSON.
Rules on top: **tools only on non-quarantined calls** (`ToolsNotAllowed`: a call holding
untrusted text never gets a tool, ADR-008 layer 1); only providers that implement tool use
(`ToolProvider`) are candidates, still inside the tenant's tier; the fixture key adds the
tool definitions and the transcript so far (normalised: text, tool calls, tool results;
not the thinking blocks), so a replayed loop takes the recorded path turn by turn; the
final answer is validated but **not repaired here**: the loop owns its turns and its limits
(`TurnResult.schema_errors`). The loop itself, its limits and the tools live in
`cashflow.disputes.agent`; no tool runs inside the gateway.

Nothing here logs prompt text or answers: quarantined calls carry untrusted email text,
and logs are not the place for it. Only names, counts, cost and status.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any, Literal, Protocol

from opentelemetry import trace
from opentelemetry.trace import SpanKind
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.config import Settings
from cashflow.db.enums import LlmCallStatus, LlmMode, LlmTask, ResidencyTier
from cashflow.llm.breaker import CircuitBreaker
from cashflow.llm.budget import RedisSpendCounter, SpendCounter
from cashflow.llm.catalog import MICRO, Catalog, ModelClass, ModelSpec, TaskSpec, load_catalog
from cashflow.llm.fixtures import (
    FixtureKey,
    FixtureStore,
    Recording,
    VectorRecording,
    VectorStore,
    embed_key,
    fixture_key,
)
from cashflow.llm.prompts import PromptStore
from cashflow.llm.providers import (
    AssistantTurn,
    Embedder,
    Message,
    Provider,
    ProviderRequest,
    ProviderResponse,
    ToolCall,
    ToolProvider,
    ToolResults,
    ToolSpec,
    ToolTurnRequest,
    TurnItem,
)
from cashflow.llm.types import (
    AiSchema,
    BudgetExceeded,
    CallContext,
    EmbedResult,
    FixtureMissing,
    GatewayResult,
    PromptRef,
    ProviderError,
    ProviderUnavailable,
    SchemaError,
    TenantPolicy,
    ToolsNotAllowed,
    Usage,
)
from cashflow.llm.usage import TenantPolicySource, UsageRecord, UsageStore
from cashflow.observability import genai, tracing

log = logging.getLogger(__name__)
_TRACER = trace.get_tracer("cashflow.llm")

# The repair turn. Its version is part of the fixture key: change the words, bump it.
REPAIR_INSTRUCTION_VERSION = 1
REPAIR_INSTRUCTION = (
    "Your answer did not match the required JSON schema. Problems:\n{errors}\n"
    "Reply again with only the corrected JSON object."
)
MAX_ERROR_TEXT = 2000
# Worst-case token estimate for the reservation: 1 token per 2 characters. Real English
# averages ~4 characters per token; Arabic and JSON use more tokens, so 2 stays on the safe
# side. Too high only holds budget for the seconds of the call; too low could overspend.
CHARS_PER_TOKEN_ESTIMATE = 2
# 3.4: the version of how a text becomes model input (the prefix, the cut). It names the
# `llm_usage` row's prompt: `embed_query@v1`, `embed_document@v1`.
EMBED_INPUT_VERSION = 1
EmbedKind = Literal["query", "document"]


# 3.6: the version of how a tool turn becomes a fixture key and a provider request. Part
# of the key: change `turn_key_parts` or the turn's wire form, bump it.
TOOL_TURN_VERSION = 1


@dataclass(frozen=True, slots=True)
class TurnResult[T: AiSchema]:
    """One turn of a tool loop (`complete_turn`). `stop = tool_use`: the model called
    `tool_calls`; run them, append `assistant` and the results, call again. `stop = final`:
    its answer, `value` when it fits the schema, else `None` with `schema_errors` (where and
    what, never the values): the loop decides whether to ask once more."""

    stop: Literal["tool_use", "final"]
    assistant: AssistantTurn
    tool_calls: tuple[ToolCall, ...]
    value: T | None
    schema_errors: str | None
    provider: str
    model: str
    usage: Usage
    cost_usd: Decimal
    status: LlmCallStatus
    mode: LlmMode
    tier: ResidencyTier


def _assistant_key(block: Mapping[str, Any]) -> dict[str, Any]:
    if block.get("type") == "text":
        return {"text": block.get("text")}
    return {"tool_use": block.get("name"), "id": block.get("id"), "input": block.get("input")}


def turn_key_parts(tools: Sequence[ToolSpec], transcript: Sequence[TurnItem]) -> dict[str, Any]:
    """What of a tool turn decides the answer, for the fixture key: the tool definitions and
    the transcript (text, tool calls with their ids and inputs, tool results). Thinking
    blocks are left out: they are the model's own output, already fixed by the earlier
    turns' keys."""
    turns: list[Any] = []
    for item in transcript:
        if isinstance(item, AssistantTurn):
            turns.append(
                {
                    "assistant": [
                        _assistant_key(b)
                        for b in item.blocks
                        if b.get("type") in ("text", "tool_use")
                    ]
                }
            )
        elif isinstance(item, ToolResults):
            turns.append(
                {"results": [[r.tool_use_id, r.content, r.is_error] for r in item.results]}
            )
        else:
            turns.append({"note": item.text})
    return {
        "version": TOOL_TURN_VERSION,
        "tools": [
            {"name": t.name, "description": t.description, "schema": dict(t.input_schema)}
            for t in tools
        ],
        "transcript": turns,
    }


def _parse_turn(text: str) -> tuple[str, AssistantTurn, tuple[ToolCall, ...], str | None]:
    """A recorded or fresh turn (`ToolProvider` JSON) → stop, blocks, calls, final text."""
    turn = json.loads(text)
    blocks = tuple(turn["blocks"])
    calls = tuple(
        ToolCall(b["id"], b["name"], b.get("input") or {})
        for b in blocks
        if b.get("type") == "tool_use"
    )
    return turn["stop"], AssistantTurn(blocks), calls, turn.get("text")


class PolicySource(Protocol):
    async def get(self, tenant_id: uuid.UUID) -> TenantPolicy: ...


class UsageSink(Protocol):
    async def write(self, record: UsageRecord) -> None: ...


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _error_summary(exc: ValidationError) -> str:
    """Where and what, never the rejected values (they may be untrusted email text)."""
    lines = [
        f"- {'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
        for err in exc.errors(include_input=False, include_url=False)
    ]
    return "\n".join(lines)[:MAX_ERROR_TEXT]


def estimate_cost(spec: ModelSpec, prompt_chars: int, max_output_tokens: int) -> Decimal:
    input_tokens = math.ceil(prompt_chars / CHARS_PER_TOKEN_ESTIMATE)
    return spec.cost(Usage(input_tokens=input_tokens, output_tokens=max_output_tokens))


@dataclass(slots=True)
class _Call:
    """What one `complete()` has done so far; becomes the `llm_usage` row."""

    tenant_id: uuid.UUID
    task: LlmTask
    prompt: PromptRef
    tier: ResidencyTier
    mode: LlmMode
    ctx: CallContext
    started: float = field(default_factory=time.perf_counter)
    provider: str | None = None
    model: str | None = None
    usage: Usage = field(default_factory=Usage)
    cost: Decimal = Decimal(0)
    # Replay: the latency the recordings measured (0 when they predate 2.6), not the
    # microseconds a file read takes, so an eval report never shows invented latency.
    replayed_ms: int = 0

    def record(self, status: LlmCallStatus) -> UsageRecord:
        return UsageRecord(
            tenant_id=self.tenant_id,
            task=self.task,
            prompt=self.prompt,
            tier=self.tier,
            mode=self.mode,
            provider=self.provider,
            model=self.model,
            usage=self.usage,
            cost_usd=self.cost,
            latency_ms=(
                self.replayed_ms
                if self.mode is LlmMode.REPLAY
                else round((time.perf_counter() - self.started) * 1000)
            ),
            status=status,
            quarantined=self.ctx.quarantined,
            workflow_id=self.ctx.workflow_id,
            trace_id=self.ctx.trace_id or tracing.current_trace_id(),
        )


class LlmGateway:
    def __init__(
        self,
        *,
        mode: LlmMode,
        catalog: Catalog,
        prompts: PromptStore,
        fixtures: FixtureStore,
        policies: PolicySource,
        spend: SpendCounter,
        usage: UsageSink,
        providers: Mapping[str, Provider],
        clock: Callable[[], dt.datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        embedder: Embedder | None = None,
        vectors: VectorStore | None = None,
    ) -> None:
        self._mode = mode
        self._embedder = embedder
        self._vectors = vectors or VectorStore(fixtures.root)
        self._catalog = catalog
        self._prompts = prompts
        self._fixtures = fixtures
        self._policies = policies
        self._spend = spend
        self._usage = usage
        self._providers = dict(providers)
        self._clock = clock
        # One breaker per provider, shared by every tenant and tier in this process.
        self.breakers = {
            name: CircuitBreaker(name, catalog.breaker, monotonic) for name in self._providers
        }

    def _candidates(self, tier: ResidencyTier) -> list[Provider]:
        """The tier's providers that have an adapter, in fallback order."""
        names = self._catalog.providers_for(tier)
        return [self._providers[name] for name in names if name in self._providers]

    async def complete[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        schema: type[T],
        ctx: CallContext,
    ) -> GatewayResult[T]:
        """One span per call (2.5): `chat {model}` with the GenAI attributes, set in
        `_finish` from the same facts as the `llm_usage` row. An exception ends it as an error."""
        with _TRACER.start_as_current_span(
            genai.CHAT, kind=SpanKind.CLIENT, attributes={genai.OPERATION: genai.CHAT}
        ):
            return await self._complete(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                schema=schema,
                ctx=ctx,
            )

    async def _complete[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        schema: type[T],
        ctx: CallContext,
    ) -> GatewayResult[T]:
        policy = await self._policies.get(tenant_id)  # 1
        task_spec = self._catalog.tasks[task]  # 2
        rendered = self._prompts.render(prompt, variables)  # 5 (before any spend)
        call = _Call(tenant_id, task, prompt, policy.tier, self._mode, ctx)

        candidates: list[Provider] = []
        if self._mode is not LlmMode.REPLAY:
            candidates = self._candidates(policy.tier)  # 3
            if not candidates:
                await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
                raise ProviderUnavailable(f"no provider available in the '{policy.tier}' tier")

        messages: tuple[Message, ...] = (Message("user", rendered.user),)
        repair_of: tuple[str, str, int] | None = None
        for attempt in (1, 2):
            key = fixture_key(
                prompt=prompt,
                variables=variables,
                schema_name=schema.__name__,
                schema_version=schema.schema_version,
                model_class=task_spec.model_class,
                repair_of=repair_of,
            )
            if not candidates:
                answer = self._fixtures.load(key)  # 6, replay (cost 0, no budget)
                call.provider, call.model = answer.provider, answer.model
                call.usage += answer.usage
                call.replayed_ms += answer.latency_ms or 0
                await self._replay_refusal(call, answer)
            else:
                request_for = partial(self._request, rendered.system, messages, schema, task_spec)
                answer = await self._call_tier(  # 3, 4, 6
                    call, policy, candidates, task_spec.model_class, request_for, key
                )

            try:
                value = schema.model_validate_json(answer.text)  # 7
            except ValidationError as exc:
                if attempt == 2:
                    await self._finish(call, LlmCallStatus.SCHEMA_ERROR)
                    raise SchemaError(f"{prompt}: answer still invalid after one repair") from None
                errors = _error_summary(exc)
                repair_of = (answer.text, errors, REPAIR_INSTRUCTION_VERSION)
                messages = (
                    *messages,
                    Message("assistant", answer.text),
                    Message("user", REPAIR_INSTRUCTION.format(errors=errors)),
                )
                continue
            status = LlmCallStatus.OK if attempt == 1 else LlmCallStatus.REPAIRED
            await self._finish(call, status)  # 8
            return GatewayResult(
                value=value,
                provider=str(call.provider),  # set by step 3 or by the recording
                model=str(call.model),
                usage=call.usage,
                cost_usd=call.cost,
                status=status,
                mode=self._mode,
                tier=policy.tier,
            )
        raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover

    @property
    def can_embed(self) -> bool:
        """Whether `embed` can answer here: replay (recorded vectors) or a local model in this
        process. False in a process without one (`LOCAL_EMBEDDINGS=false`, the default image
        on EKS): callers skip the vector instead of failing (P2-12)."""
        return self._mode is LlmMode.REPLAY or self._embedder is not None

    async def warm_embeddings(self) -> None:
        """Load the local embedding model before work arrives (P2-12b; no-op without one)."""
        warm = getattr(self._embedder, "warm", None)
        if warm is None:
            return
        spec = self._catalog.embedding
        await warm(model=spec.model, revision=spec.revision, max_seq_length=spec.max_seq_length)

    @property
    def embedding_model(self) -> str:
        """The model whose vectors `embed()` returns (stored as `embeddings.model`)."""
        return self._catalog.embedding.model

    async def embed(
        self,
        *,
        tenant_id: uuid.UUID,
        texts: Sequence[str],
        kind: EmbedKind,
        ctx: CallContext,
    ) -> EmbedResult:
        """One unit-length vector per text, in order, from the deployment's embedding model;
        one `embeddings {model}` span and one `llm_usage` row per call (not per text)."""
        with _TRACER.start_as_current_span(
            genai.EMBEDDINGS, kind=SpanKind.CLIENT, attributes={genai.OPERATION: genai.EMBEDDINGS}
        ):
            return await self._embed(tenant_id=tenant_id, texts=texts, kind=kind, ctx=ctx)

    async def _embed(
        self,
        *,
        tenant_id: uuid.UUID,
        texts: Sequence[str],
        kind: EmbedKind,
        ctx: CallContext,
    ) -> EmbedResult:
        policy = await self._policies.get(tenant_id)  # a suspended tenant stops here
        spec = self._catalog.embedding
        prefix = spec.prompts[kind]
        call = _Call(
            tenant_id,
            LlmTask.EMBED,
            PromptRef(f"embed_{kind}", EMBED_INPUT_VERSION),
            policy.tier,
            self._mode,
            ctx,
        )
        call.provider, call.model = spec.provider, spec.model
        keys = [
            embed_key(
                model=spec.model,
                revision=spec.revision,
                max_seq_length=spec.max_seq_length,
                kind=kind,
                prompt=prefix,
                text=t,
            )
            for t in texts
        ]
        if self._mode is LlmMode.REPLAY:
            recorded = [self._vectors.load(k) for k in keys]
            vectors = [r.vector for r in recorded]
            call.usage = Usage(input_tokens=sum(r.input_tokens for r in recorded))
            call.replayed_ms = sum(r.latency_ms or 0 for r in recorded)
        else:
            if self._embedder is None:
                await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
                raise ProviderUnavailable("no embedding model in this process (LocalEmbedder)")
            started = time.perf_counter()
            try:
                response = await self._embedder.embed(
                    texts,
                    model=spec.model,
                    revision=spec.revision,
                    max_seq_length=spec.max_seq_length,
                    batch_size=spec.batch_size,
                    prompt=prefix,
                )
            except ProviderError:
                await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
                raise
            vectors = response.vectors
            if len(vectors) != len(texts) or any(len(v) != spec.dim for v in vectors):
                await self._finish(call, LlmCallStatus.SCHEMA_ERROR)
                raise SchemaError(f"{spec.model}: expected {len(texts)} vectors of {spec.dim}")
            call.usage = Usage(input_tokens=response.input_tokens)
            if self._mode is LlmMode.RECORD:
                n = max(len(texts), 1)
                share = round((time.perf_counter() - started) * 1000 / n)
                now = self._clock()
                for key, vector in zip(keys, vectors, strict=True):
                    recording = VectorRecording(
                        vector, spec.provider, spec.model, response.input_tokens // n, share
                    )
                    self._vectors.save(key, recording, now)
        await self._finish(call, LlmCallStatus.OK)
        return EmbedResult(
            vectors=tuple(tuple(v) for v in vectors),
            model=spec.model,
            dim=spec.dim,
            mode=self._mode,
            tier=policy.tier,
        )

    async def complete_turn[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        tools: Sequence[ToolSpec],
        transcript: Sequence[TurnItem],
        schema: type[T],
        ctx: CallContext,
    ) -> TurnResult[T]:
        """One model turn of a tool loop; one `chat {model}` span and one `llm_usage` row."""
        if ctx.quarantined and tools:
            raise ToolsNotAllowed(f"{prompt}: a quarantined call can't be given tools")
        with _TRACER.start_as_current_span(
            genai.CHAT, kind=SpanKind.CLIENT, attributes={genai.OPERATION: genai.CHAT}
        ):
            return await self._complete_turn(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                tools=tuple(tools),
                transcript=tuple(transcript),
                schema=schema,
                ctx=ctx,
            )

    async def _complete_turn[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        tools: tuple[ToolSpec, ...],
        transcript: tuple[TurnItem, ...],
        schema: type[T],
        ctx: CallContext,
    ) -> TurnResult[T]:
        policy = await self._policies.get(tenant_id)  # 1
        task_spec = self._catalog.tasks[task]  # 2
        rendered = self._prompts.render(prompt, variables)  # 5 (before any spend)
        call = _Call(tenant_id, task, prompt, policy.tier, self._mode, ctx)
        key = fixture_key(
            prompt=prompt,
            variables=variables,
            schema_name=schema.__name__,
            schema_version=schema.schema_version,
            model_class=task_spec.model_class,
            turn=turn_key_parts(tools, transcript),
        )
        if self._mode is LlmMode.REPLAY:
            answer = self._fixtures.load(key)  # 6, replay (cost 0, no budget)
            call.provider, call.model = answer.provider, answer.model
            call.usage += answer.usage
            call.replayed_ms += answer.latency_ms or 0
            await self._replay_refusal(call, answer)
        else:
            # 3: only providers that can run a tool turn, and still only this tier's.
            candidates: list[Provider] = [
                p for p in self._candidates(policy.tier) if isinstance(p, ToolProvider)
            ]
            if not candidates:
                await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
                raise ProviderUnavailable(f"no tool-use provider in the '{policy.tier}' tier")

            def request_for(spec: ModelSpec) -> ToolTurnRequest:
                return ToolTurnRequest(
                    model=spec.model,
                    system=rendered.system,
                    first_user=rendered.user,
                    transcript=transcript,
                    tools=tools,
                    json_schema=schema.model_json_schema(),
                    schema_name=schema.__name__,
                    max_output_tokens=task_spec.max_output_tokens,
                    timeout_s=self._catalog.timeouts_s[task_spec.model_class],
                    effort=self._catalog.effort[task_spec.model_class],
                )

            answer = await self._call_tier(  # 3, 4, 6
                call, policy, candidates, task_spec.model_class, request_for, key
            )
        stop, assistant, calls, text = _parse_turn(answer.text)
        value: T | None = None
        errors: str | None = None
        status = LlmCallStatus.OK
        if stop == "final":
            try:
                value = schema.model_validate_json(text or "")  # 7, no repair here
            except ValidationError as exc:
                errors = _error_summary(exc)
                status = LlmCallStatus.SCHEMA_ERROR
        await self._finish(call, status)  # 8
        return TurnResult(
            stop="final" if stop == "final" else "tool_use",
            assistant=assistant,
            tool_calls=calls,
            value=value,
            schema_errors=errors,
            provider=str(call.provider),
            model=str(call.model),
            usage=call.usage,
            cost_usd=call.cost,
            status=status,
            mode=self._mode,
            tier=policy.tier,
        )

    def _request(
        self,
        system: str,
        messages: tuple[Message, ...],
        schema: type[AiSchema],
        task_spec: TaskSpec,
        spec: ModelSpec,
    ) -> ProviderRequest:
        return ProviderRequest(
            model=spec.model,
            system=system,
            messages=messages,
            json_schema=schema.model_json_schema(),
            schema_name=schema.__name__,
            max_output_tokens=task_spec.max_output_tokens,
            timeout_s=self._catalog.timeouts_s[task_spec.model_class],
            effort=self._catalog.effort[task_spec.model_class],
        )

    async def _call_tier(
        self,
        call: _Call,
        policy: TenantPolicy,
        candidates: list[Provider],
        model_class: ModelClass,
        request_for: Callable[[ModelSpec], ProviderRequest | ToolTurnRequest],
        key: FixtureKey,
    ) -> Recording:
        """Try the tier's providers in order; skip open breakers; fall back on outages."""
        last: ProviderError | None = None
        for provider in candidates:
            breaker = self.breakers[provider.name]
            if not breaker.allow():
                continue
            spec = self._catalog.model(provider.name, model_class)
            call.provider, call.model = provider.name, spec.model
            try:
                answer = await self._call(call, policy, provider, spec, request_for(spec), key)
            except ProviderError as exc:
                if not exc.retryable:
                    # It answered (bad request, refusal, cut-off): healthy, but another
                    # provider would get the same request, so no fallback.
                    breaker.record_success()
                    await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
                    raise
                breaker.record_failure()
                log.warning(
                    "llm provider failed; trying the next one in the tier",
                    extra={
                        "provider": provider.name,
                        "tier": policy.tier.value,
                        "breaker": breaker.state.value,
                    },
                )
                last = exc
                continue
            except BaseException:
                breaker.release()  # budget refused, cancelled: no verdict on its health
                raise
            breaker.record_success()
            return answer
        await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
        raise ProviderUnavailable(
            f"every provider in the '{policy.tier}' tier is failing or paused"
        ) from last

    async def _call(
        self,
        call: _Call,
        policy: TenantPolicy,
        provider: Provider,
        spec: ModelSpec,
        request: ProviderRequest | ToolTurnRequest,
        key: FixtureKey,
    ) -> Recording:
        """One provider call, reserved before and settled after (steps 4 and 6)."""
        chars = request.prompt_chars()
        reserved = estimate_cost(spec, chars, request.max_output_tokens)
        day = self._clock().date()
        try:
            await self._spend.reserve(call.tenant_id, day, reserved, policy.daily_budget_usd)
        except BudgetExceeded:
            await self._finish(call, LlmCallStatus.BUDGET_EXCEEDED)
            raise
        started = time.perf_counter()
        try:
            response = await _send(provider, request)
        except ProviderError as exc:
            await self._spend.settle(call.tenant_id, day, reserved, Decimal(0))
            if exc.refusal and self._mode is LlmMode.RECORD:
                # A refusal is the model's answer to this request: kept, so replay repeats it.
                refused = Recording(
                    "",
                    provider.name,
                    spec.model,
                    Usage(),
                    latency_ms=round((time.perf_counter() - started) * 1000),
                    refusal=exc.message,
                )
                self._fixtures.save(key, refused, self._clock())
            raise
        except BaseException:
            # The usage row is written by the caller: it may still fall back.
            await self._spend.settle(call.tenant_id, day, reserved, Decimal(0))
            raise
        # The provider's own charge when it reports one (OpenRouter, ADR-031), else the
        # catalog's price for the usage.
        cost = (
            response.cost_usd.quantize(MICRO, rounding=ROUND_HALF_UP)
            if response.cost_usd is not None
            else spec.cost(response.usage)
        )
        await self._spend.settle(call.tenant_id, day, reserved, cost)
        call.usage += response.usage
        call.cost += cost
        call.model = response.model
        answer = Recording(
            response.text,
            provider.name,
            response.model,
            response.usage,
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
        if self._mode is LlmMode.RECORD:
            self._fixtures.save(key, answer, self._clock())
        return answer

    async def _replay_refusal(self, call: _Call, answer: Recording) -> None:
        """A recorded refusal (3.8) is raised again, as the provider raised it."""
        if answer.refusal is not None:
            await self._finish(call, LlmCallStatus.PROVIDER_ERROR)
            raise ProviderError(answer.provider, answer.refusal, retryable=False, refusal=True)

    async def _finish(self, call: _Call, status: LlmCallStatus) -> None:
        record = call.record(status)
        genai.record_llm_call(trace.get_current_span(), record)
        log.info(
            "llm call",
            extra={
                "task": record.task.value,
                "prompt": str(record.prompt),
                "tier": record.tier.value,
                "mode": record.mode.value,
                "provider": record.provider,
                "model": record.model,
                "input_tokens": record.usage.input_tokens,
                "output_tokens": record.usage.output_tokens,
                "cache_read_tokens": record.usage.cache_read_tokens,
                "cost_usd": str(record.cost_usd),
                "latency_ms": record.latency_ms,
                "status": record.status.value,
                "quarantined": record.quarantined,
            },
        )
        await self._usage.write(record)


async def _send(provider: Provider, request: ProviderRequest | ToolTurnRequest) -> ProviderResponse:
    if isinstance(request, ToolTurnRequest):
        if not isinstance(provider, ToolProvider):  # pragma: no cover - filtered in step 3
            raise ProviderUnavailable(f"{provider.name} can't run a tool turn")
        return await provider.complete_turn(request)
    return await provider.complete(request)


class ReplayFirstGateway(LlmGateway):
    """Record mode that keeps every answer already recorded: VCR's "new episodes". It calls
    the provider (or the embedder) only for what has no recording yet, so a second recording
    run over shared steps never rewrites the first run's answers (found in 2.4b; moved here
    from `offline.py` in 3.6 so a test against the real stores can record the same way)."""

    def __init__(self, replay: LlmGateway, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._replay = replay

    async def complete[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        schema: type[T],
        ctx: CallContext,
    ) -> GatewayResult[T]:
        try:
            return await self._replay.complete(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                schema=schema,
                ctx=ctx,
            )
        except FixtureMissing:
            return await super().complete(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                schema=schema,
                ctx=ctx,
            )

    async def complete_turn[T: AiSchema](
        self,
        *,
        task: LlmTask,
        tenant_id: uuid.UUID,
        prompt: PromptRef,
        variables: dict[str, Any],
        tools: Sequence[ToolSpec],
        transcript: Sequence[TurnItem],
        schema: type[T],
        ctx: CallContext,
    ) -> TurnResult[T]:
        try:
            return await self._replay.complete_turn(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                tools=tools,
                transcript=transcript,
                schema=schema,
                ctx=ctx,
            )
        except FixtureMissing:
            return await super().complete_turn(
                task=task,
                tenant_id=tenant_id,
                prompt=prompt,
                variables=variables,
                tools=tools,
                transcript=transcript,
                schema=schema,
                ctx=ctx,
            )

    async def embed(
        self, *, tenant_id: uuid.UUID, texts: Sequence[str], kind: EmbedKind, ctx: CallContext
    ) -> EmbedResult:
        try:
            return await self._replay.embed(tenant_id=tenant_id, texts=texts, kind=kind, ctx=ctx)
        except FixtureMissing:
            return await super().embed(tenant_id=tenant_id, texts=texts, kind=kind, ctx=ctx)


def build_gateway(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    redis: Redis,
    providers: Mapping[str, Provider],
    prompts: PromptStore | None = None,
    embedder: Embedder | None = None,
    *,
    keep_recorded: bool = False,
) -> LlmGateway:
    """The gateway as the app and the workers use it: Postgres + Redis + models.toml.
    `embedder` only where texts are embedded for real (worker-agents, 3.4); replay needs none.
    `keep_recorded` (record mode only, 3.6): replay what is recorded and call only for the
    rest (`ReplayFirstGateway`), so a test records its new calls without re-recording the
    answers earlier phases' evals are scored on."""
    usage = UsageStore(sessionmaker)
    parts: dict[str, Any] = {
        # ADR-031: the global tier's first provider is a setting (LLM_GLOBAL_PRIMARY); the
        # rest of the tier keeps its fallback order, and no other tier changes.
        "catalog": load_catalog().with_global_primary(settings.llm_global_primary.value),
        "prompts": prompts or PromptStore(),
        "fixtures": FixtureStore(settings.llm_fixtures_dir),
        "policies": TenantPolicySource(sessionmaker, redis),
        "spend": RedisSpendCounter(redis, usage),
        "usage": usage,
    }
    if keep_recorded and settings.llm_mode is LlmMode.RECORD:
        replay = LlmGateway(mode=LlmMode.REPLAY, providers={}, **parts)
        return ReplayFirstGateway(
            replay, mode=LlmMode.RECORD, providers=providers, embedder=embedder, **parts
        )
    return LlmGateway(mode=settings.llm_mode, providers=providers, embedder=embedder, **parts)
