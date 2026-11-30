"""The collections activities (phase 4.1; the workflows are `cashflow.workflows.collections`,
the steps themselves `cashflow.collections.case`).

- `io` queue (worker-workflows): `collection_scan`, `collection_evaluate`, `collection_send`
  (the guarded send: the connector timeout and retry).
- `llm` queue (worker-agents): `collection_draft` (one gateway call, then the checks).

"Today" is the UAE date from the injected clock (`uae_today` in production; tests pass a
fixed date), read inside the activity, never in workflow code. Only ids and words go back.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.collections import case
from cashflow.crm.holds import uae_today
from cashflow.llm.gateway import LlmGateway
from cashflow.mail.outbound import OpenMailbox
from cashflow.workflows.types import (
    CollectionDecision,
    CollectionStepDone,
    CollectionStepRef,
    TenantRef,
)


def _invalid(exc: Exception) -> ApplicationError:
    return ApplicationError(str(exc), type="ValidationError", non_retryable=True)


class CollectionActivities:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        open_mailbox: OpenMailbox,
        today: Callable[[], dt.date] = uae_today,
    ) -> None:
        self._sessions, self._open_mailbox, self._today = sessionmaker, open_mailbox, today

    @activity.defn(name="collection_scan")
    async def collection_scan(self, ref: TenantRef) -> list[str]:
        return await case.open_cases(self._sessions, uuid.UUID(ref.tenant_id), self._today())

    @activity.defn(name="collection_evaluate")
    async def collection_evaluate(self, ref: CollectionStepRef) -> CollectionDecision:
        try:
            d = await case.evaluate(
                self._sessions, uuid.UUID(ref.tenant_id), uuid.UUID(ref.invoice_id), self._today()
            )
        except LookupError as exc:
            raise _invalid(exc) from None
        return CollectionDecision(d.kind, d.wait_days, d.step, d.message_id, d.reason)

    @activity.defn(name="collection_send")
    async def collection_send(self, ref: CollectionStepRef) -> CollectionStepDone:
        if ref.message_id is None:
            raise _invalid(ValueError("no message to send"))
        try:
            done = await case.send_step(
                self._sessions,
                uuid.UUID(ref.tenant_id),
                uuid.UUID(ref.invoice_id),
                uuid.UUID(ref.message_id),
                self._open_mailbox,
                self._today(),
            )
        except LookupError as exc:
            raise _invalid(exc) from None
        return CollectionStepDone(done.outcome, ref.message_id, done.reason)

    def all(self) -> list[Callable[..., Any]]:
        return [self.collection_scan, self.collection_evaluate, self.collection_send]


class CollectionAiActivities:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        gateway: LlmGateway,
        today: Callable[[], dt.date] = uae_today,
    ) -> None:
        self._sessions, self._gateway, self._today = sessionmaker, gateway, today

    @activity.defn(name="collection_draft")
    async def collection_draft(self, ref: CollectionStepRef) -> CollectionStepDone:
        info = activity.info()
        try:
            done = await case.draft_step(
                self._sessions,
                self._gateway,
                uuid.UUID(ref.tenant_id),
                uuid.UUID(ref.invoice_id),
                ref.step,
                self._today(),
                workflow_id=info.workflow_id,
            )
        except LookupError as exc:
            raise _invalid(exc) from None
        return CollectionStepDone(done.outcome, done.message_id, done.fallback_reason)

    def all(self) -> list[Callable[..., Any]]:
        return [self.collection_draft]
