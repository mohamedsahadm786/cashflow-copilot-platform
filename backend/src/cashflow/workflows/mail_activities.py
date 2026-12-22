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
- `mail_renew` upserts the one subscription row of the connection, and starts the cursor at
  the watch's position only if there is none (3.1b: a new Gmail mailbox is never backfilled);
- a mailbox whose authorization is gone (3.1b: `MailboxAuthExpired`) goes to `error` with
  **one** open reconnect task, however often the sync meets it (a row lock + a lookup);
- a saved position the provider no longer knows (`MailboxCursorExpired`) is replaced by a
  fresh watch's, with a task naming the gap, once (the reset only happens if the cursor is
  still the expired one);
- `classify_email` (3.2, the `llm` queue: `MailAiActivities`) leaves an email that is not
  `fetched` or already has a class alone, and writes its answer with a conditional UPDATE
  (`WHERE status = 'fetched' AND classification IS NULL`), so two runs at once store one
  class and one `ar.email.classified` event;
- `email_needs_review` moves only a still-unclassified `fetched` email, once;
- `email_sender_gate` (3.8) moves only a `classified` email of an action class whose sender
  is not a known contact (`classified` → `needs_review`, one audit row, one task), once;
- `recheck_held_senders` (P2-18, after each ERP sync) moves such an email back
  (`needs_review` → `classified`, its task `done`) only while its task is open, under a row
  lock: a repeat or a concurrent sync releases it once;
- `extract_email_facts` (3.3, `llm`) reads only a `classified` email of the four classes
  that lead to work and without a facts row; its answer goes in with a conditional UPDATE
  (`WHERE status = 'classified'`, which also locks the row) before the facts row
  (`UNIQUE (tenant_id, email_id)`), so two runs at once store one row and one
  `ar.email.facts_extracted` event; `email_facts_needs_review` moves only a `classified`
  email, once.

Only ids and S3 keys go back to the workflow: never the email's bytes or text (they would
sit in Temporal's history, readable by anyone with access to it).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import random
import uuid
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from cashflow.audit import log as audit
from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.base import (
    MailboxAuthExpired,
    MailboxConnector,
    MailboxCursorExpired,
    MessageRef,
    Subscription,
)
from cashflow.connectors.mail.gmail import GmailApp
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    ConnectionKind,
    ConnectionStatus,
    EmailClassification,
    EmailLanguage,
    EmailStatus,
    Role,
)
from cashflow.db.models.access import Tenant
from cashflow.db.models.customers import ArTask, Invoice
from cashflow.db.models.integrations import Connection, WebhookSubscription
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.events.outbox import add_event
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.types import LlmError, ProviderError, ProviderUnavailable
from cashflow.mail import classify as classifier
from cashflow.mail import extract as extractor
from cashflow.mail import sender
from cashflow.mail.limits import GMAIL_FETCH_RULE, MAX_RAW_EMAIL_BYTES, gmail_fetch_key
from cashflow.mail.parse import parse_email
from cashflow.ratelimit import Decision, Rule
from cashflow.search import index as search_index
from cashflow.security.envelope import Kms
from cashflow.storage.objects import ObjectStore, tenant_prefix
from cashflow.sync.connections import (
    MAIL_KINDS,
    open_mailbox_connector,
    receives_mail,
    receives_mail_sql,
    record_subscription,
)
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows import policies as p
from cashflow.workflows.types import (
    ClassifiedEmail,
    EmailRef,
    EmailReview,
    EmailToClassify,
    EmbeddedEmail,
    ExtractedEmail,
    FetchedEmail,
    MailCursor,
    MailPage,
    MailSyncRef,
    RenewedSubscription,
    SenderGate,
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


def _permanent(what: str) -> ApplicationError:
    """A named permanent error (a subclass) keeps the type Temporal's retry policy knows:
    the policy matches the type *name*, and `MailboxAuthExpired` is not in it."""
    return ApplicationError(what, type="PermanentConnectorError", non_retryable=True)


REAUTH_REASON = "mailbox_reauth_required"
HISTORY_REASON = "mailbox_history_expired"


async def mark_needs_review(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    email_id: uuid.UUID,
    reason: str,
) -> bool:
    """An email the classifier couldn't sort waits for a person: `fetched` → `needs_review`
    plus one audit row `email.classification_failed`. Only a still-unclassified `fetched`
    email moves (True); anything else is left as it is (False), so a repeat writes nothing."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        moved = (
            await s.execute(
                update(EmailMessage)
                .where(
                    EmailMessage.id == email_id,
                    EmailMessage.status == EmailStatus.FETCHED,
                    EmailMessage.classification.is_(None),
                )
                .values(status=EmailStatus.NEEDS_REVIEW)
                .returning(EmailMessage.id)
            )
        ).scalar_one_or_none()
        if moved is not None:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="email.classification_failed",
                subject_type="email",
                subject_id=email_id,
                details={"reason": reason, "prompt": str(classifier.PROMPT)},
            )
    return moved is not None


async def mark_facts_rejected(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    email_id: uuid.UUID,
    reason: str,
) -> bool:
    """A classified email the extractor couldn't read (no valid answer after the repair,
    the budget spent, the provider down through every retry) waits for a person:
    `classified` → `needs_review` plus one audit row `email.facts_rejected`. Only a
    `classified` email moves (True); a repeat writes nothing (False)."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        moved = (
            await s.execute(
                update(EmailMessage)
                .where(EmailMessage.id == email_id, EmailMessage.status == EmailStatus.CLASSIFIED)
                .values(status=EmailStatus.NEEDS_REVIEW)
                .returning(EmailMessage.id)
            )
        ).scalar_one_or_none()
        if moved is not None:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="email.facts_rejected",
                subject_type="email",
                subject_id=email_id,
                details={"reason": reason, "prompt": str(extractor.PROMPT)},
            )
    return moved is not None


async def mark_reauth_required(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    message: str,
) -> bool:
    """The mailbox's authorization is gone: the connection → `error` (its message, never a
    token) and **one** open `manual_action` task for the tenant admin to reconnect. The
    connection row is locked first, so two activities failing at once still write one
    task; a repeat while the task is open writes nothing new. True if a task was opened."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        config = (
            await s.execute(
                select(Connection.config).where(Connection.id == connection_id).with_for_update()
            )
        ).scalar_one_or_none()
        if config is None:
            return False
        await s.execute(
            update(Connection)
            .where(Connection.id == connection_id)
            .values(
                status=ConnectionStatus.ERROR,
                last_error=message[:200],
                last_error_at=text("now()"),
            )
        )
        open_task = (
            await s.execute(
                select(ArTask.id).where(
                    ArTask.kind == ArTaskKind.MANUAL_ACTION,
                    ArTask.status == ArTaskStatus.OPEN,
                    ArTask.details["reason"].astext == REAUTH_REASON,
                    ArTask.details["connection_id"].astext == str(connection_id),
                )
            )
        ).first()
        if open_task is not None:
            return False
        mailbox = str(config.get("mailbox", "the mailbox"))
        details = {"reason": REAUTH_REASON, "connection_id": str(connection_id), "mailbox": mailbox}
        s.add(
            ArTask(
                tenant_id=tenant_id,
                kind=ArTaskKind.MANUAL_ACTION,
                title=f"Mailbox {mailbox} needs to be connected again (its authorization "
                "expired or was revoked)",
                details=details,
                assignee_role=Role.TENANT_ADMIN,
            )
        )
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="connection.error",
            subject_type="connection",
            subject_id=connection_id,
            details=details | {"error": message[:200]},
        )
    return True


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
        fetch_rule: Rule = GMAIL_FETCH_RULE,
        kms: Kms | None = None,
        gmail: GmailApp | None = None,
    ) -> None:
        self._sessions, self._store, self._limiter = sessionmaker, store, limiter
        self._allow_fake = allow_fake
        # Production always uses GMAIL_FETCH_RULE (80/min). Tests that fetch the whole
        # 110-email corpus in one go pass a wider rule, or they would wait on the limiter.
        self._fetch_rule = fetch_rule
        self._open = open_connector  # tests swap in a connector of their own
        self._kms, self._gmail = kms, gmail  # a real Gmail mailbox's token + our OAuth client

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
                s, connection_id, allow_fake=self._allow_fake, kms=self._kms, gmail=self._gmail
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
        async with tenant_transaction(self._sessions, tenant_id) as s:
            config = await s.scalar(select(Connection.config).where(Connection.id == connection_id))
        if config is not None and not receives_mail(config):
            # 3.10: a send-only mailbox: nothing is listed, so nothing is fetched.
            return MailPage([], None, False)
        connector, _, cursor = await self._connector(tenant_id, connection_id)
        stored = cursor.get("history_id")
        saved = stored if isinstance(stored, str) else None
        try:
            async with self._guard(tenant_id, connection_id):
                try:
                    page = await connector.list_new(saved, p.MAIL_PAGE_SIZE)
                except MailboxCursorExpired:
                    return await self._history_expired(tenant_id, connection_id, connector, saved)
        finally:
            await connector.aclose()
        return MailPage([r.message_id for r in page.refs], page.cursor, page.more)

    async def _history_expired(
        self,
        tenant_id: uuid.UUID,
        connection_id: uuid.UUID,
        connector: MailboxConnector,
        expired: str | None,
    ) -> MailPage:
        """The provider forgot our position (Gmail keeps history about a week): watch again,
        start from its fresh position, and tell a person which window may hold mail we
        never listed. No silent gap. Only the run that still sees the expired cursor
        resets it (under the row lock); a concurrent one just reads the new position."""
        sub = await connector.subscribe()
        if sub.start_cursor is None or not sub.start_cursor.isdecimal():
            raise _permanent("mailbox history expired and the new watch has no position")
        now = dt.datetime.now(dt.UTC).replace(microsecond=0)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            row = (
                await s.execute(
                    select(Connection.cursor, Connection.last_synced_at, Connection.kind)
                    .where(Connection.id == connection_id)
                    .with_for_update()
                )
            ).one()
            current = row.cursor.get("history_id")
            if current != expired:  # another run reset (or moved) it already
                return MailPage([], current if isinstance(current, str) else None, False)
            await record_subscription(s, tenant_id, connection_id, row.kind, sub)
            await s.execute(
                update(Connection)
                .where(Connection.id == connection_id)
                .values(cursor={**row.cursor, "history_id": sub.start_cursor})
            )
            since = row.last_synced_at
            details = {
                "reason": HISTORY_REASON,
                "connection_id": str(connection_id),
                "expired_cursor": expired,
                "new_cursor": sub.start_cursor,
                "gap_from": since.astimezone(dt.UTC).isoformat() if since else None,
                "gap_to": now.isoformat(),
            }
            when = f"{since.astimezone(dt.UTC):%Y-%m-%d %H:%M} UTC" if since else "the last sync"
            s.add(
                ArTask(
                    tenant_id=tenant_id,
                    kind=ArTaskKind.MANUAL_ACTION,
                    title=f"Mailbox history expired: mail between {when} and "
                    f"{now:%Y-%m-%d %H:%M} UTC may need a manual check",
                    details=details,
                    assignee_role=Role.TENANT_ADMIN,
                )
            )
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="mailbox.history_reset",
                subject_type="connection",
                subject_id=connection_id,
                details=details,
            )
        return MailPage([], sub.start_cursor, False)

    @contextlib.asynccontextmanager
    async def _guard(self, tenant_id: uuid.UUID, connection_id: uuid.UUID) -> AsyncIterator[None]:
        """Around every provider call: a lost authorization → the connection in `error` +
        one reconnect task; any named permanent error → the type Temporal won't retry."""
        try:
            yield
        except MailboxAuthExpired as exc:
            await mark_reauth_required(self._sessions, tenant_id, connection_id, str(exc))
            raise _permanent(str(exc)) from None
        except PermanentConnectorError as exc:
            if type(exc) is PermanentConnectorError:
                raise
            raise _permanent(str(exc)) from None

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
            async with self._guard(tenant_id, connection_id):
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
            gmail_fetch_key(tenant_id, connection_id), self._fetch_rule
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
                        receives_mail_sql(),  # 3.10: a send-only mailbox has no watch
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
            async with self._guard(tenant_id, connection_id):
                sub = await (connector.renew(old) if old is not None else connector.subscribe())
        finally:
            await connector.aclose()
        async with tenant_transaction(self._sessions, tenant_id) as s:
            # The first watch also starts the cursor (a new mailbox is read from now on).
            await record_subscription(s, tenant_id, connection_id, kind, sub)
        return RenewedSubscription(
            str(connection_id), sub.expires_at.astimezone(dt.UTC).isoformat()
        )

    # ---------------------------------------------------------------- after the AI step
    @activity.defn(name="email_needs_review")
    async def email_needs_review(self, review: EmailReview) -> bool:
        """The workflow's fallback when `classify_email` failed for good (the provider stayed
        down through every retry): the email waits for a person instead of sitting
        unclassified in `fetched`, where nobody looks."""
        return await mark_needs_review(
            self._sessions,
            uuid.UUID(review.tenant_id),
            uuid.UUID(review.email_id),
            review.reason[:200],
        )

    @activity.defn(name="email_facts_needs_review")
    async def email_facts_needs_review(self, review: EmailReview) -> bool:
        """The workflow's fallback when `extract_email_facts` failed for good: the classified
        email waits for a person instead of sitting in `classified` with no facts."""
        return await mark_facts_rejected(
            self._sessions,
            uuid.UUID(review.tenant_id),
            uuid.UUID(review.email_id),
            review.reason[:200],
        )

    @activity.defn(name="email_sender_gate")
    async def email_sender_gate(self, ref: EmailToClassify) -> SenderGate:
        """3.8: an action-class email from a sender who is not a known contact never starts
        work (`cashflow.mail.sender`): `needs_review`, an audit row and a task. Safe twice:
        only a `classified` email moves, and the answer is the same."""
        result = await sender.gate_email(
            self._sessions, uuid.UUID(ref.tenant_id), uuid.UUID(ref.email_id)
        )
        return SenderGate(ref.email_id, result.outcome, result.passed)

    @activity.defn(name="recheck_held_senders")
    async def recheck_held_senders(self, ref: TenantRef) -> list[EmailRef]:
        """P2-18, after each ERP sync: the emails held by the sender gate whose sender the
        ERP has added since, released (`cashflow.mail.sender.release_known_senders`: task
        closed, audit, outbox, one transaction) for `ErpSync` to run through `EmailIngest`
        again. Safe twice: a released email is not released again; one released but not
        re-run yet comes back, and its run's workflow id refuses a second start."""
        tenant_id = uuid.UUID(ref.tenant_id)
        found = await sender.release_known_senders(self._sessions, tenant_id)
        return [EmailRef(ref.tenant_id, str(r.connection_id), r.message_id) for r in found]

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.mail_list_new,
            self.mail_save_cursor,
            self.fetch_email,
            self.list_mail_connections,
            self.mail_renew,
            self.email_needs_review,
            self.email_facts_needs_review,
            self.email_sender_gate,
            self.recheck_held_senders,
        ]


class MailAiActivities:
    """The mailbox's `llm` activities (the `worker-agents` process): the classifier (3.2),
    the extractor (3.3) and the search vector (3.4)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], gateway: LlmGateway) -> None:
        self._sessions, self._gateway = sessionmaker, gateway

    @activity.defn(name="classify_email")
    async def classify_email(self, ref: EmailToClassify) -> ClassifiedEmail:
        """Sort one stored email (`cashflow.mail.classify`); store the answer, its outbox
        event `ar.email.classified` (ADR-006) and an audit row in one transaction.

        The model is called **outside** any transaction (seconds, not milliseconds), as in
        the 2.4 AI step, with the same failure handling:
        - an outage (`ProviderUnavailable`, a retryable `ProviderError`) is raised, so
          Temporal retries it (`LLM_RETRY`); after the last attempt the workflow sends the
          email to a person (`email_needs_review`);
        - any other refusal of the gateway (the day's budget spent, an answer that still
          doesn't fit the schema after one repair, a provider refusal) is no reason to
          retry: the email goes to `needs_review` now. Never a guessed class.
        """
        tenant_id, email_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.email_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            row = (
                await s.execute(
                    select(
                        EmailMessage.status,
                        EmailMessage.classification,
                        EmailMessage.language,
                        EmailMessage.subject,
                        EmailMessage.body_text,
                    ).where(EmailMessage.id == email_id)
                )
            ).one_or_none()
        if row is None:
            raise _invalid("email not found")
        if row.status is not EmailStatus.FETCHED or row.classification is not None:
            return _unchanged(ref.email_id, row.classification, row.language)
        try:
            result = await classifier.classify(
                self._gateway, tenant_id, row.subject, row.body_text, activity.info().workflow_id
            )
        except LlmError as exc:
            if isinstance(exc, ProviderUnavailable) or (
                isinstance(exc, ProviderError) and exc.retryable
            ):
                raise
            why = type(exc).__name__
            activity.logger.warning("email classification skipped", extra={"why": why})
            if await mark_needs_review(self._sessions, tenant_id, email_id, why):
                return ClassifiedEmail(ref.email_id, "needs_review")
            return await self._current(tenant_id, email_id)
        verdict = result.value
        by = f"{classifier.PROMPT} {result.model}"
        async with tenant_transaction(self._sessions, tenant_id) as s:
            stored = (
                await s.execute(
                    update(EmailMessage)
                    .where(
                        EmailMessage.id == email_id,
                        EmailMessage.status == EmailStatus.FETCHED,
                        EmailMessage.classification.is_(None),
                    )
                    .values(
                        classification=EmailClassification(verdict.classification),
                        language=EmailLanguage(verdict.language),
                        classification_confidence=Decimal(str(round(verdict.confidence, 3))),
                        classified_by=by,
                        status=EmailStatus.CLASSIFIED,
                    )
                    .returning(EmailMessage.id)
                )
            ).scalar_one_or_none()
            if stored is not None:
                details = {
                    "email_id": str(email_id),
                    "classification": verdict.classification,
                    "language": verdict.language,
                    "classified_by": by,
                }
                await add_event(
                    s,
                    tenant_id=tenant_id,
                    event_type="ar.email.classified",
                    aggregate_type="email",
                    aggregate_id=email_id,
                    payload=details,
                )
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.AGENT,
                    actor_id=None,
                    action="email.classified",
                    subject_type="email",
                    subject_id=email_id,
                    details=details,
                )
        if stored is None:  # a concurrent run (or a person) got there first
            return await self._current(tenant_id, email_id)
        return ClassifiedEmail(ref.email_id, "classified", verdict.classification, verdict.language)

    async def _current(self, tenant_id: uuid.UUID, email_id: uuid.UUID) -> ClassifiedEmail:
        async with tenant_transaction(self._sessions, tenant_id) as s:
            row = (
                await s.execute(
                    select(EmailMessage.classification, EmailMessage.language).where(
                        EmailMessage.id == email_id
                    )
                )
            ).one()
        return _unchanged(str(email_id), row.classification, row.language)

    @activity.defn(name="extract_email_facts")
    async def extract_email_facts(self, ref: EmailToClassify) -> ExtractedEmail:
        """Read the facts of one classified email (`cashflow.mail.extract`), check them
        against its text, and store the row, the email's new status, the outbox event
        `ar.email.facts_extracted` and an audit row in one transaction.

        - Not `classified`, or a facts row exists → `unchanged`, **no model call**.
        - Spam or other → `skipped`: those are not read for facts (a person still sees them).
        - The model is called outside any transaction; failures as in `classify_email`: an
          outage is raised (Temporal retries; then the workflow's `email_facts_needs_review`),
          any other refusal (`SchemaError` after the one repair, the budget) → `needs_review`
          now, never a guess.
        - Valid facts → `extracted`; facts with an invoice number or amount that isn't in the
          email → stored with `is_valid = false` and its reasons, the email `needs_review`.
        """
        tenant_id, email_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.email_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            row = (
                await s.execute(
                    select(
                        EmailMessage.status,
                        EmailMessage.classification,
                        EmailMessage.subject,
                        EmailMessage.body_text,
                    ).where(EmailMessage.id == email_id)
                )
            ).one_or_none()
            done: bool | None = await s.scalar(
                select(ExtractedEmailFacts.is_valid).where(ExtractedEmailFacts.email_id == email_id)
            )
        if row is None:
            raise _invalid("email not found")
        if done is not None or row.status is not EmailStatus.CLASSIFIED:
            return ExtractedEmail(ref.email_id, "unchanged", done)
        if row.classification is None or row.classification.value not in extractor.EXTRACT_CLASSES:
            return ExtractedEmail(ref.email_id, "skipped")
        async with tenant_transaction(self._sessions, tenant_id) as s:
            # P2-17: the tenant's own invoice number format (RLS: its own row only).
            pattern: str = (await s.execute(select(Tenant.invoice_number_pattern))).scalar_one()
        try:
            result = await extractor.extract(
                self._gateway,
                tenant_id,
                row.subject,
                row.body_text,
                activity.info().workflow_id,
                pattern=pattern,
            )
        except LlmError as exc:
            if isinstance(exc, ProviderUnavailable) or (
                isinstance(exc, ProviderError) and exc.retryable
            ):
                raise
            why = type(exc).__name__
            activity.logger.warning("email extraction skipped", extra={"why": why})
            if await mark_facts_rejected(self._sessions, tenant_id, email_id, why):
                return ExtractedEmail(ref.email_id, "needs_review")
            return ExtractedEmail(ref.email_id, "unchanged")
        fitted = extractor.fit(result.value, pattern)
        facts = fitted.facts
        by = f"{extractor.PROMPT} {result.model}"
        async with tenant_transaction(self._sessions, tenant_id) as s:
            known = set(
                (
                    await s.scalars(
                        select(Invoice.number).where(Invoice.number.in_(facts.invoice_refs))
                    )
                ).all()
            )
            checked = extractor.check(
                facts, row.subject, row.body_text, known, pattern, fitted.dropped
            )
            status = EmailStatus.EXTRACTED if checked.is_valid else EmailStatus.NEEDS_REVIEW
            # The UPDATE first: it locks the email, so a concurrent run waits here and then
            # finds it no longer `classified` (one row, one event).
            moved = (
                await s.execute(
                    update(EmailMessage)
                    .where(
                        EmailMessage.id == email_id,
                        EmailMessage.status == EmailStatus.CLASSIFIED,
                    )
                    .values(status=status)
                    .returning(EmailMessage.id)
                )
            ).scalar_one_or_none()
            if moved is not None:
                s.add(
                    ExtractedEmailFacts(
                        tenant_id=tenant_id,
                        email_id=email_id,
                        schema_version=facts.schema_version,
                        facts=extractor.stored_facts(facts),
                        is_valid=checked.is_valid,
                        validation_errors=checked.validation_errors,
                        extractor_model=by,
                    )
                )
                await add_event(
                    s,
                    tenant_id=tenant_id,
                    event_type="ar.email.facts_extracted",
                    aggregate_type="email",
                    aggregate_id=email_id,
                    payload={"email_id": str(email_id), "is_valid": checked.is_valid},
                )
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.AGENT,
                    actor_id=None,
                    action="email.facts_extracted" if checked.is_valid else "email.facts_rejected",
                    subject_type="email",
                    subject_id=email_id,
                    # Codes, fields, invoice numbers and amounts: never the quoted text.
                    details={
                        "email_id": str(email_id),
                        "is_valid": checked.is_valid,
                        "extractor_model": by,
                        "reason": None if checked.is_valid else "facts_not_in_email",
                        "validation_errors": checked.validation_errors,
                    },
                )
        if moved is None:  # a concurrent run (or a person) got there first
            return ExtractedEmail(ref.email_id, "unchanged")
        outcome = "extracted" if checked.is_valid else "needs_review"
        return ExtractedEmail(ref.email_id, outcome, checked.is_valid)

    @activity.defn(name="embed_email")
    async def embed_email(self, ref: EmailToClassify) -> EmbeddedEmail:
        """Make one email searchable (3.4, `cashflow.search.index`): its subject + body are
        embedded once (the local model, through the gateway), the vector stored in
        `embeddings`. Only the work classes are indexed (spam and other: `skipped`). The
        same text already embedded by this model, for this email or another one, is never
        embedded again (`unchanged`, `reused`). Errors are raised: Temporal retries; after
        the last attempt the workflow leaves the email unsearchable (it is still stored,
        classified and read: nothing else depends on the vector)."""
        tenant_id, email_id = uuid.UUID(ref.tenant_id), uuid.UUID(ref.email_id)
        async with tenant_transaction(self._sessions, tenant_id) as s:
            sources = await search_index.email_sources(s, [email_id])
        if not sources:
            return EmbeddedEmail(ref.email_id, "skipped")
        summary = await search_index.index_sources(
            self._sessions,
            self._gateway,
            tenant_id,
            sources,
            workflow_id=activity.info().workflow_id,
        )
        if summary.text_only:  # P2-12: no embedding model in this process (the tsv is generated)
            return EmbeddedEmail(ref.email_id, "text_only")
        if summary.embedded:
            return EmbeddedEmail(ref.email_id, "embedded")
        return EmbeddedEmail(ref.email_id, "reused" if summary.reused else "unchanged")

    def all(self) -> list[Callable[..., Any]]:
        return [self.classify_email, self.extract_email_facts, self.embed_email]


def _unchanged(
    email_id: str, classification: EmailClassification | None, language: EmailLanguage | None
) -> ClassifiedEmail:
    return ClassifiedEmail(
        email_id,
        "unchanged",
        classification.value if classification is not None else None,
        language.value if language is not None else None,
    )
