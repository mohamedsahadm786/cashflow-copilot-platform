"""The dispute triage's activities (phase 3.6; the workflow is `cashflow.workflows.disputes`).

- `open_dispute` (`io`): `cashflow.disputes.triage.open_dispute`, idempotent per source
  email; it checks the dispute id it is given is the one derived from the email.
- `recommend_dispute` (`llm`): the agent run + its stored recommendation; heartbeats after
  every model turn and tool call (`DISPUTE_HEARTBEAT`).
- `escalate_dispute` (`io`): the workflow's fallback when the agent failed for good.

Only ids and action words go back to the workflow: never facts, evidence or rationale.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.disputes import triage
from cashflow.llm.gateway import LlmGateway
from cashflow.workflows.types import DisputeOpened, DisputeRecommended, DisputeRef, TriageRef


class DisputeActivities:
    """The triage's `io` activities (worker-workflows)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessionmaker

    @activity.defn(name="open_dispute")
    async def open_dispute(self, ref: TriageRef) -> DisputeOpened:
        tenant_id = uuid.UUID(ref.tenant_id)
        dispute_id = uuid.UUID(ref.dispute_id)
        if triage.dispute_id_for(ref.tenant_id, ref.email_id) != dispute_id:
            raise ApplicationError(
                "the dispute id is not the one derived from this email",
                type="ValidationError",
                non_retryable=True,
            )
        opened = await triage.open_dispute(
            self._sessions,
            tenant_id,
            uuid.UUID(ref.email_id),
            dispute_id,
            activity.info().workflow_id,
        )
        return DisputeOpened(opened.dispute_id, opened.outcome, opened.reason)

    @activity.defn(name="escalate_dispute")
    async def escalate_dispute(self, ref: DisputeRef) -> DisputeRecommended:
        done = await triage.escalate_unavailable(
            self._sessions, uuid.UUID(ref.tenant_id), uuid.UUID(ref.dispute_id)
        )
        return DisputeRecommended(
            done.dispute_id, done.outcome, done.action, done.escalation_required
        )

    def all(self) -> list[Callable[..., Any]]:
        return [self.open_dispute, self.escalate_dispute]


class DisputeAiActivities:
    """The triage's `llm` activity (worker-agents): the dispute agent."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], gateway: LlmGateway) -> None:
        self._sessions, self._gateway = sessionmaker, gateway

    @activity.defn(name="recommend_dispute")
    async def recommend_dispute(self, ref: DisputeRef) -> DisputeRecommended:
        """One agent run over the dispute, stored as its recommendation. A dispute that is
        not `investigating` any more is left alone (no model call). An outage is raised
        (Temporal retries; the workflow then escalates); every other refusal ends the run
        with `escalate` inside the agent."""
        done, _ = await triage.recommend(
            self._sessions,
            self._gateway,
            uuid.UUID(ref.tenant_id),
            uuid.UUID(ref.dispute_id),
            workflow_id=activity.info().workflow_id,
            on_progress=activity.heartbeat,
        )
        return DisputeRecommended(
            done.dispute_id, done.outcome, done.action, done.escalation_required
        )

    def all(self) -> list[Callable[..., Any]]:
        return [self.recommend_dispute]
