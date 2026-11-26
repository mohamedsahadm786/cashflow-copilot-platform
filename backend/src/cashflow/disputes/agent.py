"""The dispute agent: our own bounded tool loop over the gateway (phase 3.6, ADR-026).

    outcome = await run_agent(gateway, tools, case, ctx)

**Why our own loop, not LangGraph** (the user's decision, 26 Nov 2026; ADR-026): the
durable state machine is the Temporal workflow (retries, resume, history); inside one
activity the agent is a short loop that fits on a screen. LangGraph would add its own
checkpoint layer next to Temporal's (with 4 deserialization advisories in 2025-26), and the
gateway must own every model call. Re-evaluate when agents need branching multi-agent
graphs that outgrow one loop.

**The loop** (each turn = one `LlmGateway.complete_turn`, prompt `dispute_agent@v1`, task
`reason` = Sonnet):
1. the model sees the case (`DisputeCase.prompt_view`: validated fields only) and the five
   read-only tools (`cashflow.disputes.tools`);
2. it calls tools (several at once when it wants) or answers with a `DisputeRecommendation`;
3. each tool result is stored as evidence and shown with its handle (`E1` ...);
4. **hard limits, in code:** at most `MAX_TOOL_CALLS` (8) tool calls and `WALL_TIME_S` (60 s)
   for the whole run, model and tools together. The 9th call is refused and the run stops;
   time up stops it too. Either way the stored action is `escalate`, with the reason;
5. an answer that doesn't fit the schema gets **one** repair turn (the errors, never the
   values); still invalid → `escalate`.

**The checks after the answer (code, BLUEPRINT 13.4)** (`check`): every claim's
`evidence_id` is one of THIS run's handles; a recommendation other than `escalate` cites at
least one; a credit (`full_credit` / `partial_credit`) needs an amount, at most the claimed
amount (when the customer named one; `full_credit` = exactly it) and at most the invoice's
open amount, and a linked invoice; any other action has no amount. **Anything invalid →
`escalate`** with the validation errors recorded, never a corrected guess.

**Escalation (code, not the model; BLUEPRINT 7):** the disputed amount (the claimed amount,
else the recommended one) against the tenant's credit-note limits: within the lowest role's
limit → no escalation; above it → `escalation_required`, `needs_role` = the smallest role
whose limit covers it; above every limit → `above_every_limit` (nobody approves in the app;
3.7 routes it to a manual action). A group exposure flag or an `escalate` action also sets
`escalation_required`. This never changes the recommended action: it says who decides.

Nothing here acts: the outcome is stored as a recommendation that waits for a person (3.7).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from cashflow.db.enums import LlmTask
from cashflow.disputes.case import DisputeCase
from cashflow.disputes.tools import DisputeTools, Evidence
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.providers import ToolResult, ToolResults, TurnItem, UserNote
from cashflow.llm.schemas import CREDIT_ACTIONS, DisputeRecommendation
from cashflow.llm.types import BudgetExceeded, CallContext, PromptRef, ProviderError, SchemaError

PROMPT = PromptRef("dispute_agent", 1)
TASK = LlmTask.REASON
MAX_TOOL_CALLS = 8  # BLUEPRINT 14 "Agent limits"
WALL_TIME_S = 60.0
REPAIR_NOTE = (
    "Your final answer did not match the required JSON schema. Problems:\n{errors}\n"
    "Reply again with only the corrected JSON object."
)


@dataclass(frozen=True, slots=True)
class Limits:
    max_tool_calls: int = MAX_TOOL_CALLS
    wall_time_s: float = WALL_TIME_S


DEFAULT_LIMITS = Limits()


@dataclass
class AgentOutcome:
    """What one run decided, and why; becomes `disputes.recommendation`."""

    action: str
    amount: Decimal | None
    rationale: str
    claims: list[dict[str, Any]]
    stop_reason: str  # answered | tool_call_limit | time_limit | schema_invalid |
    #                   checks_failed | gateway_refused
    validation_errors: list[str] = field(default_factory=list)
    model_action: str | None = None  # the model's own action, when code overrode it
    model_amount: str | None = None
    tool_calls: int = 0
    refused_tool_calls: int = 0
    model_turns: int = 0
    cost_usd: Decimal = Decimal(0)
    latency_ms: int = 0
    model: str | None = None
    group_exposure_flag: bool | None = None
    escalation_required: bool = False
    needs_role: str | None = None
    above_every_limit: bool = False
    evidence: list[dict[str, str]] = field(default_factory=list)

    def stored(self, prompt: str = str(PROMPT)) -> dict[str, Any]:
        return {
            "action": self.action,
            "amount": None if self.amount is None else str(self.amount),
            "rationale": self.rationale,
            "claims": self.claims,
            "stop_reason": self.stop_reason,
            "validation_errors": self.validation_errors,
            "model_action": self.model_action,
            "model_amount": self.model_amount,
            "tool_calls": self.tool_calls,
            "refused_tool_calls": self.refused_tool_calls,
            "model_turns": self.model_turns,
            "cost_usd": str(self.cost_usd),
            "latency_ms": self.latency_ms,
            "prompt": prompt,
            "model": self.model,
            "group_exposure_flag": self.group_exposure_flag,
            "escalation_required": self.escalation_required,
            "needs_role": self.needs_role,
            "above_every_limit": self.above_every_limit,
            "evidence": self.evidence,
        }


def check(
    rec: DisputeRecommendation, evidence: list[Evidence], case: DisputeCase
) -> tuple[list[str], list[dict[str, Any]], Decimal | None]:
    """The code's checks on an answer: (errors, the claims mapped to rows, the amount)."""
    errors: list[str] = []
    by_handle = {e.handle: e for e in evidence}
    claims: list[dict[str, Any]] = []
    for c in rec.claims:
        e = by_handle.get(c.evidence_id)
        if e is None:
            errors.append(f"claim cites {c.evidence_id}, which is not evidence of this run")
            continue
        claims.append(
            {"text": c.text, "evidence_id": c.evidence_id, "evidence_row_id": str(e.row_id)}
        )
    if rec.action != "escalate" and not rec.claims:
        errors.append(f"{rec.action} cites no evidence")
    amount = None if rec.amount is None else Decimal(rec.amount)
    if rec.action in CREDIT_ACTIONS:
        if amount is None or amount <= 0:
            errors.append(f"{rec.action} needs a positive amount")
        else:
            if case.invoice_id is None or case.invoice_open_amount is None:
                errors.append("a credit needs the dispute's invoice, and it has none")
            elif amount > case.invoice_open_amount:
                errors.append(
                    f"amount {amount} is above the invoice's open amount {case.invoice_open_amount}"
                )
            if case.claimed_amount is not None:
                if amount > case.claimed_amount:
                    errors.append(f"amount {amount} is above the claimed {case.claimed_amount}")
                elif rec.action == "full_credit" and amount != case.claimed_amount:
                    errors.append(
                        f"full_credit of {amount} is not the claimed {case.claimed_amount}"
                    )
                elif rec.action == "partial_credit" and amount == case.claimed_amount:
                    errors.append("partial_credit of the whole claimed amount")
    elif amount is not None:
        errors.append(f"{rec.action} must have no amount")
    return errors, claims, amount


def escalation(case: DisputeCase, outcome: AgentOutcome) -> None:
    """Who must decide (BLUEPRINT 7): set on the outcome, never changing its action."""
    at_stake = case.claimed_amount if case.claimed_amount is not None else outcome.amount
    limits = [c for c in case.credit_limits if c.max_amount is not None]
    if at_stake is not None and limits:
        covering = [c for c in limits if c.max_amount is not None and c.max_amount >= at_stake]
        if not covering:
            outcome.above_every_limit = True
            outcome.needs_role = None
        else:
            outcome.needs_role = covering[0].role
        lowest = limits[0].role
        outcome.escalation_required = outcome.above_every_limit or outcome.needs_role != lowest
    if outcome.group_exposure_flag or outcome.action == "escalate":
        outcome.escalation_required = True


def _escalate(reason: str, errors: list[str], rationale: str) -> AgentOutcome:
    return AgentOutcome(
        action="escalate",
        amount=None,
        rationale=rationale,
        claims=[],
        stop_reason=reason,
        validation_errors=errors,
    )


async def run_agent(
    gateway: LlmGateway,
    tools: DisputeTools,
    case: DisputeCase,
    ctx: CallContext,
    *,
    limits: Limits = DEFAULT_LIMITS,
    on_progress: Callable[[], None] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> AgentOutcome:
    """One bounded run over one dispute. Raises what the activity should retry (an outage:
    `ProviderUnavailable`, a retryable `ProviderError`) and what is a bug (`FixtureMissing`,
    `PromptError`, `ToolsNotAllowed`); a refusal (the budget, an answer that never fits, a
    provider's refusal) ends the run with `escalate`."""
    started = monotonic()
    transcript: list[TurnItem] = []
    variables = {"case": case.prompt_view()}
    turns = 0
    cost = Decimal(0)
    model: str | None = None
    group_flag: bool | None = None
    repaired = False
    refused = 0

    def finish(outcome: AgentOutcome) -> AgentOutcome:
        outcome.tool_calls = tools.calls
        outcome.refused_tool_calls = refused
        outcome.model_turns = turns
        outcome.cost_usd = cost
        outcome.latency_ms = round((monotonic() - started) * 1000)
        outcome.model = model
        outcome.group_exposure_flag = group_flag
        outcome.evidence = [
            {"handle": e.handle, "kind": e.kind.value, "ref": e.ref, "row_id": str(e.row_id)}
            for e in tools.evidence
        ]
        escalation(case, outcome)
        return outcome

    def left() -> float:
        return limits.wall_time_s - (monotonic() - started)

    while True:
        if left() <= 0:
            return finish(_escalate("time_limit", [], "Stopped at the time limit."))
        try:
            result = await asyncio.wait_for(
                gateway.complete_turn(
                    task=TASK,
                    tenant_id=tools.tenant_id,
                    prompt=PROMPT,
                    variables=variables,
                    tools=tools.specs,
                    transcript=transcript,
                    schema=DisputeRecommendation,
                    ctx=ctx,
                ),
                timeout=left(),
            )
        except TimeoutError:
            return finish(_escalate("time_limit", [], "Stopped at the time limit."))
        except (BudgetExceeded, SchemaError, ProviderError) as exc:
            # An outage is retried by Temporal; a bug (a missing recording, a bad prompt,
            # tools on a quarantined call) fails loudly. The rest is a refusal: a person.
            if isinstance(exc, ProviderError) and exc.retryable:
                raise
            why = type(exc).__name__
            return finish(_escalate("gateway_refused", [why], "The model call was refused."))
        turns += 1
        cost += result.cost_usd
        model = result.model
        if on_progress is not None:
            on_progress()

        if result.stop == "tool_use":
            transcript.append(result.assistant)
            answers: list[ToolResult] = []
            for call in result.tool_calls:
                if tools.calls >= limits.max_tool_calls:
                    refused += 1
                    answers.append(
                        ToolResult(call.id, '{"error": "tool-call limit reached"}', True)
                    )
                    continue
                try:
                    out = await asyncio.wait_for(tools.run(call.name, call.input), timeout=left())
                except TimeoutError:
                    return finish(_escalate("time_limit", [], "Stopped at the time limit."))
                if out.group_exposure_flag is not None:
                    group_flag = out.group_exposure_flag
                answers.append(ToolResult(call.id, out.content, out.is_error))
                if on_progress is not None:
                    on_progress()
            transcript.append(ToolResults(tuple(answers)))
            if refused:
                return finish(
                    _escalate(
                        "tool_call_limit",
                        [f"tool call {limits.max_tool_calls + 1} refused"],
                        f"Stopped: more than {limits.max_tool_calls} tool calls.",
                    )
                )
            continue

        rec = result.value
        if rec is None:
            if repaired:
                return finish(
                    _escalate("schema_invalid", [result.schema_errors or ""], "No valid answer.")
                )
            repaired = True
            transcript += [
                result.assistant,
                UserNote(REPAIR_NOTE.format(errors=result.schema_errors or "")),
            ]
            continue

        errors, claims, amount = check(rec, tools.evidence, case)
        if errors:
            failed = _escalate("checks_failed", errors, rec.rationale)
            failed.model_action, failed.model_amount = rec.action, rec.amount
            failed.claims = claims
            return finish(failed)
        return finish(
            AgentOutcome(
                action=rec.action,
                amount=amount,
                rationale=rec.rationale,
                claims=claims,
                stop_reason="answered",
            )
        )
