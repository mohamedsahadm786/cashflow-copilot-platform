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

Nothing here logs prompt text or answers: quarantined calls carry untrusted email text,
and logs are not the place for it. Only names, counts, cost and status.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from typing import Any, Protocol

from opentelemetry import trace
from opentelemetry.trace import SpanKind
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.config import Settings
from cashflow.db.enums import LlmCallStatus, LlmMode, LlmTask, ResidencyTier
from cashflow.llm.breaker import CircuitBreaker
from cashflow.llm.budget import RedisSpendCounter, SpendCounter
from cashflow.llm.catalog import Catalog, ModelClass, ModelSpec, TaskSpec, load_catalog
from cashflow.llm.fixtures import FixtureKey, FixtureStore, Recording, fixture_key
from cashflow.llm.prompts import PromptStore
from cashflow.llm.providers import Message, Provider, ProviderRequest
from cashflow.llm.types import (
    AiSchema,
    BudgetExceeded,
    CallContext,
    GatewayResult,
    PromptRef,
    ProviderError,
    ProviderUnavailable,
    SchemaError,
    TenantPolicy,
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
    ) -> None:
        self._mode = mode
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
        request_for: Callable[[ModelSpec], ProviderRequest],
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
        request: ProviderRequest,
        key: FixtureKey,
    ) -> Recording:
        """One provider call, reserved before and settled after (steps 4 and 6)."""
        chars = len(request.system) + sum(len(m.content) for m in request.messages)
        reserved = estimate_cost(spec, chars, request.max_output_tokens)
        day = self._clock().date()
        try:
            await self._spend.reserve(call.tenant_id, day, reserved, policy.daily_budget_usd)
        except BudgetExceeded:
            await self._finish(call, LlmCallStatus.BUDGET_EXCEEDED)
            raise
        started = time.perf_counter()
        try:
            response = await provider.complete(request)
        except BaseException:
            # The usage row is written by the caller: it may still fall back.
            await self._spend.settle(call.tenant_id, day, reserved, Decimal(0))
            raise
        cost = spec.cost(response.usage)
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


def build_gateway(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    redis: Redis,
    providers: Mapping[str, Provider],
    prompts: PromptStore | None = None,
) -> LlmGateway:
    """The gateway as the app and the workers use it: Postgres + Redis + models.toml."""
    usage = UsageStore(sessionmaker)
    return LlmGateway(
        mode=settings.llm_mode,
        catalog=load_catalog(),
        prompts=prompts or PromptStore(),
        fixtures=FixtureStore(settings.llm_fixtures_dir),
        policies=TenantPolicySource(sessionmaker, redis),
        spend=RedisSpendCounter(redis, usage),
        usage=usage,
        providers=providers,
    )
