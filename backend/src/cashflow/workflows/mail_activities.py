"""The mailbox's `io` activities (phase 3.1a): list, fetch, save the cursor, renew the watch.

Each one is **safe to run twice** (Temporal retries an activity whose worker died before it
reported back):
- `mail_list_new` only reads (the cursor and the provider); it commits nothing;
- `mail_save_cursor` moves the cursor **forward only** (a numeric compare in the UPDATE), so
  a late or repeated save, or a second sync running at the same time, can't move it back;
- `fetch_email` returns the stored row if the message was fetched before. Otherwise S3
  first, then one transaction with the row and its outbox event `ar.email.received`
  (`INSERT ... ON CONFLICT DO NOTHING`: a concurrent fetch of the same message writes
  nothing and no second event). The S3 key holds the SHA-256, so a retry rewrites the same
  bytes at the same place;
- `mail_renew` upserts the one subscription row of the connection.

Only ids and S3 keys go back to the workflow: never the email's bytes or text (they would
sit in Temporal's history, readable by anyone with access to it).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import random
import uuid
from collections.abc import Callable
from typing import Any, Protocol

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.audit import log as audit
from cashflow.connectors.mail.base import MailboxConnector, MessageRef, Subscription
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ConnectionKind,
    ConnectionStatus,
    EmailStatus,
    MailProvider,
    Role,
)
from cashflow.db.models.customers import ArTask
from cashflow.db.models.integrations import Connection, WebhookSubscription
from cashflow.db.models.mail import EmailMessage
from cashflow.events.outbox import add_event
from cashflow.mail.limits import GMAIL_FETCH_RULE, MAX_RAW_EMAIL_BYTES, gmail_fetch_key
from cashflow.mail.parse import parse_email
from cashflow.ratelimit import Decision, Rule
from cashflow.storage.objects import ObjectStore, tenant_prefix
from cashflow.sync.connections import MAIL_KINDS, open_mailbox_connector
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows import policies as p
from cashflow.workflows.types import (
    EmailRef,
    FetchedEmail,
    MailCursor,
    MailPage,
    MailSyncRef,
    RenewedSubscription,
    TenantRef,
)

RATE_LIMIT_SPREAD_S = 60  # a rate-limited fetch waits its turn plus up to a minute of jitter

# Forward only: the stored position is replaced only by a larger one (Gmail's historyId is
# a uint64, so compare as numeric, never as text: "9" > "10" as text).
_SAVE_CURSOR = text(
    """
    UPDATE connections
    SET cursor = jsonb_set(cursor, '{history_id}', to_jsonb(CAST(:h AS text))),
        last_synced_at = now(),
        updated_at = now()
    WHERE id = :c
      AND (cursor->>'history_id' IS NULL
           OR CAST(cursor->>'history_id' AS numeric) < CAST(:h AS numeric))
    """
)


class Limiter(Protocol):
    """`cashflow.ratelimit.RateLimiter` (Redis); a fake in unit tests."""

    async def hit(self, key: str, rule: Rule) -> Decision | None: ...


def _invalid(what: str) -> ApplicationError:
    return ApplicationError(what, type="ValidationError", non_retryable=True)


def email_object_key(tenant_id: uuid.UUID, received: dt.datetime, sha256: str) -> str:
    """`tenants/{t}/email/{received date, UTC}/{sha256}.eml` (BLUEPRINT 16, as built 3.1a)."""
    day = received.astimezone(dt.UTC).date().isoformat()
    return f"{tenant_prefix(tenant_id)}email/{day}/{sha256}.eml"


class MailActivities:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        store: ObjectStore,
        limiter: Limiter,
        *,
        allow_fake: bool,
        open_connector: Callable[..., Any] = open_mailbox_connector,
    ) -> None:
        self._sessions, self._store, self._limiter = sessionmaker, store, limiter
        self._allow_fake = allow_fake
        self._open = open_connector  # tests swap in a connector of their own

    async def _connector(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID
    ) -> tuple[MailboxConnector, ConnectionKind, dict[str, Any]]:
        async with tenant_transaction(self._sessions, tenant_id) as s:
            row = (
                await s.execute(
                    select(Connection.kind, Connection.cursor).where(Connection.id == connection_id)
                )
            ).one_or_none()
            connector: MailboxConnector = await self._open(
                s, connection_id, allow_fake=self._allow_fake
            )
        if row is None:  # pragma: no cover - the open above already refused it
            raise _invalid("mail connection not found")
        return connector, row.kind, dict(row.cursor)

    # ---------------------------------------------------------------- the sync loop
    @activity.defn(name="mail_list_new")
    async def mail_list_new(self, ref: MailSyncRef) -> MailPage:
        """Up to a page of message ids after the saved cursor. Commits nothing: the workflow
        saves the cursor only once a child exists for every id of the page."""
        tenant_id, connection_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.connection_id)
        connector, _, cursor = await self._connector(tenant_id, connection_id)
        try:
            saved = cursor.get("history_id")
            page = await connector.list_new(
                saved if isinstance(saved, str) else None, p.MAIL_PAGE_SIZE
            )
        finally:
            await connector.aclose()
        return MailPage([r.message_id for r in page.refs], page.cursor, page.more)

    @activity.defn(name="mail_save_cursor")
    async def mail_save_cursor(self, cursor: MailCursor) -> bool:
        """Store the position; True if it moved (False: an equal or newer one is there)."""
        if not cursor.history_id.isdecimal():
            raise _invalid("a mailbox cursor is a decimal position")
        tenant_id = uuid.UUID(cursor.ref.tenant_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            result = await s.execute(
                _SAVE_CURSOR, {"h": cursor.history_id, "c": uuid.UUID(cursor.ref.connection_id)}
            )
        return bool(getattr(result, "rowcount", 0))

    # ---------------------------------------------------------------- one message
    @activity.defn(name="fetch_email")
    async def fetch_email(self, ref: EmailRef) -> FetchedEmail:
        """Fetch one message, store the `.eml` in S3 and its row + `ar.email.received`."""
        tenant_id, connection_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.connection_id)
        if (found := await self._existing(tenant_id, connection_id, ref.message_id)) is not None:
            return FetchedEmail(str(found), "duplicate")
        connector, kind, _ = await self._connector(tenant_id, connection_id)
        try:
            await self._rate_limit(tenant_id, connection_id, kind)
            raw = await connector.fetch(MessageRef(ref.message_id))
        finally:
            await connector.aclose()
        if raw.size > MAX_RAW_EMAIL_BYTES:
            return await self._too_large(tenant_id, connection_id, ref.message_id, raw.size)

        sha256 = hashlib.sha256(raw.data).hexdigest()
        parsed = parse_email(raw.data)
        key = email_object_key(tenant_id, parsed.received_at, sha256)
        await self._store.put(tenant_id, key, raw.data, "message/rfc822")
        async with tenant_transaction(self._sessions, tenant_id) as s:
            email_id = (
                await s.execute(
                    insert(EmailMessage)
                    .values(
                        tenant_id=tenant_id,
                        connection_id=connection_id,
                        provider_message_id=ref.message_id,
                        thread_id=parsed.thread_id,
                        from_email=parsed.from_email,
                        subject=parsed.subject,
                        received_at=parsed.received_at,
                        object_key=key,
                        size_bytes=raw.size,
                        sha256=sha256,
                        body_text=parsed.body_text,
                        attachments=[a.as_json() for a in parsed.attachments],
                    )
                    .on_conflict_do_nothing(
                        index_elements=["tenant_id", "connection_id", "provider_message_id"]
                    )
                    .returning(EmailMessage.id)
                )
            ).scalar_one_or_none()
            if email_id is not None:
                await add_event(
                    s,
                    tenant_id=tenant_id,
                    event_type="ar.email.received",
                    aggregate_type="email",
                    aggregate_id=email_id,
                    payload={"email_id": str(email_id), "connection_id": str(connection_id)},
                )
        if email_id is None:  # a concurrent fetch of the same message won; it wrote the row
            found = await self._existing(tenant_id, connection_id, ref.message_id)
            if found is None:  # pragma: no cover - the winner's row is committed by now
                raise RuntimeError("the email row vanished after a conflict")
            return FetchedEmail(str(found), "duplicate")
        return FetchedEmail(str(email_id), "stored")

    async def _existing(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID, message_id: str
    ) -> uuid.UUID | None:
        async with tenant_transaction(self._sessions, tenant_id) as s:
            found: uuid.UUID | None = await s.scalar(
                select(EmailMessage.id).where(
                    EmailMessage.connection_id == connection_id,
                    EmailMessage.provider_message_id == message_id,
                )
            )
        return found

    async def _rate_limit(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID, kind: ConnectionKind
    ) -> None:
        """Gmail: 80 fetches a minute per mailbox. Over it → a retryable error with a spread
        wait, so Temporal tries again later (Redis down → allowed: the limiter fails open,
        and Gmail's own 429 is a transient error anyway)."""
        if kind is not ConnectionKind.GMAIL:
            return
        decision = await self._limiter.hit(
            gmail_fetch_key(tenant_id, connection_id), GMAIL_FETCH_RULE
        )
        if decision is None or decision.allowed:
            return
        wait = decision.retry_after + random.uniform(0, RATE_LIMIT_SPREAD_S)  # noqa: S311
        raise ApplicationError(
            "mailbox fetch rate limit reached",
            type="RateLimited",
            next_retry_delay=dt.timedelta(seconds=wait),
        )

    async def _too_large(
        self, tenant_id: uuid.UUID, connection_id: uuid.UUID, message_id: str, size: int
    ) -> FetchedEmail:
        """A row with no object, no text, `needs_review`, plus one task for the tenant admin
        (like 2.4c's unknown bank account): nothing disappears without a person knowing."""
        async with tenant_transaction(self._sessions, tenant_id) as s:
            email_id = (
                await s.execute(
                    insert(EmailMessage)
                    .values(
                        tenant_id=tenant_id,
                        connection_id=connection_id,
                        provider_message_id=message_id,
                        received_at=dt.datetime.now(dt.UTC),
                        size_bytes=size,
                        status=EmailStatus.NEEDS_REVIEW,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["tenant_id", "connection_id", "provider_message_id"]
                    )
                    .returning(EmailMessage.id)
                )
            ).scalar_one_or_none()
            if email_id is not None:
                details = {
                    "reason": "email_too_large",
                    "size": size,
                    "limit": MAX_RAW_EMAIL_BYTES,
                    "message_id": message_id,
                    "connection_id": str(connection_id),
                    "email_id": str(email_id),
                }
                s.add(
                    ArTask(
                        tenant_id=tenant_id,
                        kind=ArTaskKind.MANUAL_ACTION,
                        title=f"Email too large to read ({size // (1024 * 1024)} MB): "
                        "open it in the mailbox",
                        details=details,
                        assignee_role=Role.TENANT_ADMIN,
                    )
                )
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.SYSTEM,
                    actor_id=None,
                    action="email.rejected_too_large",
                    subject_type="email",
                    subject_id=email_id,
                    details=details,
                )
        if email_id is None:
            found = await self._existing(tenant_id, connection_id, message_id)
            if found is None:  # pragma: no cover - the winner's row is committed by now
                raise RuntimeError("the email row vanished after a conflict")
            return FetchedEmail(str(found), "duplicate")
        return FetchedEmail(str(email_id), "too_large")

    # ---------------------------------------------------------------- the watch
    @activity.defn(name="list_mail_connections")
    async def list_mail_connections(self, ref: TenantRef) -> list[str]:
        """The tenant's mailbox connections that aren't disabled, oldest first."""
        async with tenant_transaction(self._sessions, uuid.UUID(ref.tenant_id)) as s:
            ids = (
                await s.scalars(
                    select(Connection.id)
                    .where(
                        Connection.kind.in_(MAIL_KINDS),
                        Connection.status != ConnectionStatus.DISABLED,
                    )
                    .order_by(Connection.created_at, Connection.id)
                )
            ).all()
        return [str(i) for i in ids]

    @activity.defn(name="mail_renew")
    async def mail_renew(self, ref: MailSyncRef) -> RenewedSubscription:
        """Renew the mailbox's watch (or make the first one) and store its new expiry."""
        tenant_id, connection_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.connection_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            current = (
                await s.execute(
                    select(WebhookSubscription).where(
                        WebhookSubscription.connection_id == connection_id
                    )
                )
            ).scalar_one_or_none()
            old = (
                Subscription(current.external_id, current.expires_at, current.client_state_hash)
                if current is not None
                else None
            )
        connector, kind, _ = await self._connector(tenant_id, connection_id)
        try:
            sub = await (connector.renew(old) if old is not None else connector.subscribe())
        finally:
            await connector.aclose()
        values = {
            "provider": MailProvider(kind.value),
            "external_id": sub.external_id,
            "client_state_hash": sub.client_state_hash,
            "expires_at": sub.expires_at,
        }
        async with tenant_transaction(self._sessions, tenant_id) as s:
            await s.execute(
                insert(WebhookSubscription)
                .values(tenant_id=tenant_id, connection_id=connection_id, **values)
                .on_conflict_do_update(
                    index_elements=["tenant_id", "connection_id"],
                    set_={**values, "updated_at": text("now()")},
                )
            )
        return RenewedSubscription(
            str(connection_id), sub.expires_at.astimezone(dt.UTC).isoformat()
        )

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.mail_list_new,
            self.mail_save_cursor,
            self.fetch_email,
            self.list_mail_connections,
            self.mail_renew,
        ]
