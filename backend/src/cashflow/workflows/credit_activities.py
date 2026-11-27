"""The `CreditNoteSaga`'s activities (phase 3.7; the workflow is
`cashflow.workflows.credit_notes`, the steps themselves `cashflow.disputes.credit` and
`cashflow.mail.outbound`).

All run on the `io` queue (worker-workflows). `create_credit_note_in_erp` and `send_email`
call outside systems (the tenant's ERP, its mailbox) and use the connector timeout and
retry; the rest are database steps. Only ids and outcome words go back to the workflow.

The ERP and the mailbox are opened per call by the injected openers (`connection_opener`,
`mailbox_opener`): the tenant's ERP / mailbox connection, read in the tenant's transaction.
Tests inject one shared fake, so a retried step meets the same ERP.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.connectors.mail.base import MailboxConnector
from cashflow.connectors.mail.gmail import GmailApp
from cashflow.db.enums import ConnectionStatus
from cashflow.db.models.integrations import Connection
from cashflow.disputes import credit
from cashflow.disputes.credit import OpenErp, StateError, Step
from cashflow.mail import outbound
from cashflow.mail.outbound import OpenMailbox
from cashflow.security.envelope import Kms
from cashflow.sync.connections import MAIL_KINDS, SENT_MAIL_ROOT, open_mailbox_connector
from cashflow.workflows.types import (
    DisputeRef,
    EInvoiceUpdate,
    OutboundRef,
    SagaFailure,
    SagaStep,
)


def mailbox_opener(
    *,
    allow_fake: bool,
    kms: Kms | None,
    gmail: GmailApp | None,
    sent_mail_root: Path = SENT_MAIL_ROOT,
) -> OpenMailbox:
    """v1: the tenant's oldest mailbox connection that isn't disabled sends its replies."""

    async def open_mailbox(s: AsyncSession, tenant_id: uuid.UUID) -> MailboxConnector | None:
        connection_id = await s.scalar(
            select(Connection.id)
            .where(
                Connection.kind.in_(sorted(MAIL_KINDS)),
                Connection.status != ConnectionStatus.DISABLED,
            )
            .order_by(Connection.created_at)
            .limit(1)
        )
        if connection_id is None:
            return None
        return await open_mailbox_connector(
            s,
            connection_id,
            allow_fake=allow_fake,
            kms=kms,
            gmail=gmail,
            sent_mail_root=sent_mail_root,
        )

    return open_mailbox


def _step(done: Step) -> SagaStep:
    return SagaStep(done.outcome, done.credit_note_id, done.message_id, done.reason)


def _invalid(exc: Exception) -> ApplicationError:
    # A missing row or a state the step can't act on won't change on a retry.
    return ApplicationError(str(exc), type="ValidationError", non_retryable=True)


class CreditNoteActivities:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        open_erp: OpenErp,
        open_mailbox: OpenMailbox,
    ) -> None:
        self._sessions, self._open_erp, self._open_mailbox = sessionmaker, open_erp, open_mailbox

    @staticmethod
    def _ids(ref: DisputeRef) -> tuple[uuid.UUID, uuid.UUID]:
        return uuid.UUID(ref.tenant_id), uuid.UUID(ref.dispute_id)

    @activity.defn(name="create_credit_note_in_erp")
    async def create_credit_note_in_erp(self, ref: DisputeRef) -> SagaStep:
        try:
            return _step(
                await credit.create_in_erp(self._sessions, self._open_erp, *self._ids(ref))
            )
        except (LookupError, StateError) as exc:
            raise _invalid(exc) from None

    @activity.defn(name="einvoice_mode")
    async def einvoice_mode(self, ref: DisputeRef) -> SagaStep:
        try:
            return _step(await credit.einvoice_mode(self._sessions, *self._ids(ref)))
        except (LookupError, StateError) as exc:
            raise _invalid(exc) from None

    @activity.defn(name="record_einvoice_status")
    async def record_einvoice_status(self, update: EInvoiceUpdate) -> SagaStep:
        try:
            return _step(
                await credit.record_einvoice(
                    self._sessions,
                    uuid.UUID(update.tenant_id),
                    uuid.UUID(update.dispute_id),
                    update.code,
                    update.reason,
                )
            )
        except (LookupError, ValueError) as exc:
            raise _invalid(exc) from None

    @activity.defn(name="einvoice_overdue")
    async def einvoice_overdue(self, ref: DisputeRef) -> SagaStep:
        try:
            return _step(await credit.einvoice_overdue(self._sessions, *self._ids(ref)))
        except LookupError as exc:
            raise _invalid(exc) from None

    @activity.defn(name="resolve_dispute")
    async def resolve_dispute(self, ref: DisputeRef) -> SagaStep:
        try:
            return _step(await credit.resolve(self._sessions, *self._ids(ref)))
        except (LookupError, StateError) as exc:
            raise _invalid(exc) from None

    @activity.defn(name="draft_reply")
    async def draft_reply(self, ref: DisputeRef) -> SagaStep:
        try:
            return _step(await credit.draft_reply(self._sessions, *self._ids(ref)))
        except LookupError as exc:
            raise _invalid(exc) from None

    @activity.defn(name="message_state")
    async def message_state(self, ref: OutboundRef) -> SagaStep:
        try:
            status = await credit.message_status(
                self._sessions, uuid.UUID(ref.tenant_id), uuid.UUID(ref.message_id)
            )
        except LookupError as exc:
            raise _invalid(exc) from None
        return SagaStep(status, message_id=ref.message_id)

    @activity.defn(name="send_email")
    async def send_email(self, ref: OutboundRef) -> SagaStep:
        """The saga's LAST step: the allowlist and the caps re-checked, then the mailbox."""
        try:
            sent = await outbound.send_message(
                self._sessions,
                uuid.UUID(ref.tenant_id),
                uuid.UUID(ref.message_id),
                self._open_mailbox,
            )
        except LookupError as exc:
            raise _invalid(exc) from None
        return SagaStep(sent.outcome, message_id=sent.message_id, reason=sent.reason)

    @activity.defn(name="saga_failed")
    async def saga_failed(self, failure: SagaFailure) -> SagaStep:
        """The compensation (`cashflow.disputes.credit.failed`): never a reversal."""
        tenant_id = uuid.UUID(failure.tenant_id)
        if failure.message_id is not None:
            await outbound.fail_message(
                self._sessions, tenant_id, uuid.UUID(failure.message_id), failure.reason
            )
        try:
            done = await credit.failed(
                self._sessions,
                tenant_id,
                uuid.UUID(failure.dispute_id),
                failure.stage,
                failure.reason,
            )
        except LookupError as exc:
            raise _invalid(exc) from None
        return _step(done)

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.create_credit_note_in_erp,
            self.einvoice_mode,
            self.record_einvoice_status,
            self.einvoice_overdue,
            self.resolve_dispute,
            self.draft_reply,
            self.message_state,
            self.send_email,
            self.saga_failed,
        ]
