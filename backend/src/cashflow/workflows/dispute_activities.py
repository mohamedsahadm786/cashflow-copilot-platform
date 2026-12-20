"""The dispute triage's activities (phase 3.6; the workflow is `cashflow.workflows.disputes`).

- `open_dispute` (`io`): `cashflow.disputes.triage.open_dispute`, idempotent per source
  email; it checks the dispute id it is given is the one derived from the email.
- `recommend_dispute` (`llm`): the agent run + its stored recommendation; heartbeats after
  every model turn and tool call (`DISPUTE_HEARTBEAT`).
- `escalate_dispute` (`io`): the workflow's fallback when the agent failed for good.
- `dispute_state` (`io`, 3.7): the dispute's status after a person's decision (the
  `approval` signal only says "look again").
- `remind_decision` (`io`, 3.7): one audit row per reminder about an item waiting for a
  person (a dispute, an outbound message), none for an item already decided.
- `embed_dispute` (`llm`, 3.7): the dispute's search text embedded (opened, resolved), so
  `find_similar_cases` finds it next time; best effort.

Only ids and action words go back to the workflow: never facts, evidence or rationale.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.audit import log as audit
from cashflow.db.enums import ActorType, CreditNoteStatus, DisputeStatus, OutboundStatus
from cashflow.db.models.actions import CreditNote, OutboundMessage
from cashflow.db.models.ledger import AuditLog
from cashflow.db.models.search import Dispute
from cashflow.disputes import triage
from cashflow.llm.gateway import LlmGateway
from cashflow.search import index as search_index
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows.types import (
    DecisionReminder,
    DisputeOpened,
    DisputeRecommended,
    DisputeRef,
    DisputeState,
    EmbeddedDispute,
    TriageRef,
)

WAITING = frozenset({DisputeStatus.RECOMMENDED, DisputeStatus.AWAITING_CONTROLLER})
REMINDER_ACTION = "{}.decision_reminder"  # dispute.decision_reminder, outbound_message...


def _not_found(what: str) -> ApplicationError:
    return ApplicationError(f"{what} not found", type="ValidationError", non_retryable=True)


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

    @activity.defn(name="dispute_state")
    async def dispute_state(self, ref: DisputeRef) -> DisputeState:
        async with tenant_transaction(self._sessions, uuid.UUID(ref.tenant_id)) as s:
            status = await s.scalar(
                select(Dispute.status).where(Dispute.id == uuid.UUID(ref.dispute_id))
            )
            if status is None:
                raise _not_found("dispute")
            note = await s.scalar(
                select(CreditNote.id).where(
                    CreditNote.dispute_id == uuid.UUID(ref.dispute_id),
                    CreditNote.status == CreditNoteStatus.REQUESTED,
                )
            )
        return DisputeState(status.value, status in WAITING, None if note is None else str(note))

    @activity.defn(name="remind_decision")
    async def remind_decision(self, reminder: DecisionReminder) -> bool:
        """One audit row per reminder number (the queues show the oldest first). False when
        there is nothing to do: already reminded, or the item is decided."""
        tenant_id, subject_id = uuid.UUID(reminder.tenant_id), uuid.UUID(reminder.subject_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            if reminder.subject_type == "dispute":
                d = await s.scalar(select(Dispute.status).where(Dispute.id == subject_id))
                if d is None:
                    raise _not_found("dispute")
                status, waiting = d.value, d in WAITING
            elif reminder.subject_type == "outbound_message":
                m = await s.scalar(
                    select(OutboundMessage.status).where(OutboundMessage.id == subject_id)
                )
                if m is None:
                    raise _not_found("outbound message")
                status, waiting = m.value, m is OutboundStatus.DRAFT
            else:
                raise ApplicationError(
                    f"nothing to remind about: {reminder.subject_type}",
                    type="ValidationError",
                    non_retryable=True,
                )
            if not waiting:
                return False
            action = REMINDER_ACTION.format(reminder.subject_type)
            done = await s.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.subject_id == subject_id,
                    AuditLog.action == action,
                    AuditLog.details["reminder"].as_integer() == reminder.number,
                )
            )
            if done:
                return False
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action=action,
                subject_type=reminder.subject_type,
                subject_id=subject_id,
                details={"reminder": reminder.number, "status": status},
            )
        return True

    def all(self) -> list[Callable[..., Any]]:
        return [self.open_dispute, self.escalate_dispute, self.dispute_state, self.remind_decision]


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

    @activity.defn(name="embed_dispute")
    async def embed_dispute(self, ref: DisputeRef) -> EmbeddedDispute:
        """Index one dispute for search (`cashflow.search.index`, as `embed_email`): its
        text (customer, claim type, outcome, our notes) embedded once by the local model,
        `disputes.tsv` written from the same text. Called when a dispute is opened and
        again when it is resolved (the outcome is part of its text). Errors are raised;
        the workflow treats a failure as "not searchable yet" (`make embed-backfill`)."""
        tenant_id, dispute_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.dispute_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            sources = await search_index.dispute_sources(s, [dispute_id])
        if not sources:
            raise _not_found("dispute")
        summary = await search_index.index_sources(
            self._sessions,
            self._gateway,
            tenant_id,
            sources,
            workflow_id=activity.info().workflow_id,
        )
        if summary.text_only:  # P2-12: searchable by full text; no vector in this process
            return EmbeddedDispute(ref.dispute_id, "text_only")
        if summary.embedded:
            return EmbeddedDispute(ref.dispute_id, "embedded")
        return EmbeddedDispute(ref.dispute_id, "reused" if summary.reused else "unchanged")

    def all(self) -> list[Callable[..., Any]]:
        return [self.recommend_dispute, self.embed_dispute]
