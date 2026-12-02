"""Draft one reminder: the model through the gateway, then the code checks, else the template
(phase 4.1).

    drafted = await draft_reminder(gateway, tenant_id, facts, rules, workflow_id)

**The call:** prompt `collection_reminder@v2` (`PROMPT`; v2 since phase 4.2's finding: a
final notice names the next step, a member of our team will contact them), task `draft`
(Sonnet, the `mid` class), the facts as one JSON variable and nothing else (no email text,
no other customer). Not quarantined: the input is our own checked fields (ADR-008:
privileged code sees validated fields only); the output is still treated as untrusted
text and checked in code.

**The decision:** every check passes → the model's draft (`source = model`). Any check fails
→ the reviewed template (`source = template`, `fallback_reason = checks_failed`, the failed
checks kept). The model can't answer (its answer doesn't fit the schema after the gateway's
repair, the provider refuses or is down, the tenant's AI budget is spent) → the template,
`fallback_reason = model_error:<kind>`. A missing recording (`FixtureMissing`) or a broken
prompt is a bug, not a fallback: it is raised.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from cashflow.collections.checks import Issue, Rules, check_draft
from cashflow.collections.facts import ReminderFacts
from cashflow.collections.templates import TEMPLATE, render
from cashflow.db.enums import LlmTask
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import ReminderDraft
from cashflow.llm.types import (
    BudgetExceeded,
    CallContext,
    PromptRef,
    ProviderError,
    ProviderUnavailable,
    SchemaError,
)

PROMPT = PromptRef("collection_reminder", 2)  # production; v1 stays locked for its recordings
TASK = LlmTask.DRAFT
FALLBACK_CHECKS = "checks_failed"


@dataclass(frozen=True, slots=True)
class Drafted:
    subject: str
    body: str
    language: str
    source: str  # model | template
    prompt: str | None  # collection_reminder@v2 (the model's), else None
    model: str | None
    fallback_reason: str | None
    issues: list[Issue] = field(default_factory=list)  # the model draft's failed checks
    cost_usd: Decimal = Decimal(0)
    model_subject: str | None = None  # what the model wrote, kept for the eval
    model_body: str | None = None

    @property
    def template(self) -> str:
        """`outbound_messages.template`: which text this is."""
        return (self.prompt or str(PROMPT)) if self.source == "model" else TEMPLATE

    def checks_json(self) -> list[dict[str, Any]]:
        return [i.as_json() for i in self.issues]


def variables(facts: ReminderFacts) -> dict[str, Any]:
    return {"facts": facts.as_prompt()}


def from_template(facts: ReminderFacts, reason: str, issues: list[Issue] | None = None) -> Drafted:
    subject, body = render(facts)
    return Drafted(
        subject=subject,
        body=body,
        language=facts.language,
        source="template",
        prompt=None,
        model=None,
        fallback_reason=reason,
        issues=issues or [],
    )


async def draft_reminder(
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    facts: ReminderFacts,
    rules: Rules,
    workflow_id: str | None = None,
    prompt: PromptRef = PROMPT,
) -> Drafted:
    """`prompt` is the production version; another version only replays a frozen eval set
    (with the rules that version was written under)."""
    try:
        answer = await gateway.complete(
            task=TASK,
            tenant_id=tenant_id,
            prompt=prompt,
            variables=variables(facts),
            schema=ReminderDraft,
            ctx=CallContext(workflow_id=workflow_id),
        )
    except SchemaError:
        return from_template(facts, "model_error:schema")
    except BudgetExceeded:
        return from_template(facts, "model_error:budget")
    except ProviderUnavailable:
        return from_template(facts, "model_error:unavailable")
    except ProviderError as exc:
        return from_template(
            facts, "model_error:refusal" if exc.refusal else "model_error:provider"
        )
    draft = answer.value
    issues = check_draft(draft.subject, draft.body, draft.language, rules)
    if issues:
        return replace(
            from_template(facts, FALLBACK_CHECKS, issues),
            cost_usd=answer.cost_usd,
            model=answer.model,
            model_subject=draft.subject,
            model_body=draft.body,
        )
    return Drafted(
        subject=draft.subject,
        body=draft.body,
        language=draft.language,
        source="model",
        prompt=str(prompt),
        model=answer.model,
        fallback_reason=None,
        cost_usd=answer.cost_usd,
        model_subject=draft.subject,
        model_body=draft.body,
    )
