"""The real Gmail connector against Postgres + Redis and a fake Google (phase 3.1b).

The phase's proof: `make gmail-connect`'s steps write the connection under RLS with the
refresh token sealed (the plaintext is in no column and no audit row); a `MailboxSync` with
`GmailMailbox` ingests the mail that arrived **after** the connection and none of what was
already in the inbox. Also: an expired authorization → the connection in `error` with one
reconnect task, however often it's met; a reconnect closes the task and keeps the cursor;
an expired history position → a fresh watch, a gap task, no silent loss; disconnect.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from email.message import EmailMessage
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Worker

from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.base import MailboxSendNotAllowed, OutboundEmail
from cashflow.connectors.mail.gmail import GMAIL_READONLY, GMAIL_SEND, GmailApp, GmailMailbox
from cashflow.connectors.mail.gmail_connect import (
    Connected,
    connect_mailbox,
    disconnect_mailboxes,
)
from cashflow.db.enums import ConnectionKind
from cashflow.ratelimit import RateLimiter, Rule
from cashflow.security.envelope import Kms, kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection, open_mailbox_connector, read_secret
from cashflow.tenancy.context import tenant_transaction
from cashflow.workflows import policies as p
from cashflow.workflows.mail import EmailIngest, MailboxSync, email_workflow_id
from cashflow.workflows.mail_activities import MailActivities
from cashflow.workflows.types import ClassifiedEmail, EmailToClassify, MailPage, MailSyncRef
from tests.fake_google import MAILBOX, TOPIC, FakeGoogle
from tests.integration.helpers import drop_tenant, migrate_test_db, running_app
from tests.unit.test_gmail_connect import Browser

pytestmark = pytest.mark.integration

TABLES = (
    "outbox",
    "ar_tasks",
    "email_messages",
    "webhook_receipts",
    "webhook_subscriptions",
    "connections",
)


@pytest.fixture(scope="module", autouse=True)
def _migrated() -> None:
    migrate_test_db()


def _mail(n: int) -> bytes:
    msg = EmailMessage()
    msg["Message-ID"] = f"<gmail-int-{n}-{uuid.uuid4().hex[:8]}@customer.example>"
    msg["Date"] = "Tue, 24 Nov 2026 09:00:00 +0400"
    msg["From"] = "ap@customer.example"
    msg["To"] = MAILBOX
    msg["Subject"] = f"Remittance advice {n}"
    msg.set_content(f"We paid AED 24,085.00 against INV-2026-0076 (advice {n}).")
    return msg.as_bytes()


class Gmail:
    def __init__(self, app: FastAPI, tenant_id: uuid.UUID) -> None:
        self.app, self.tenant_id = app, tenant_id
        self.google = FakeGoogle()
        self.gmail_app: GmailApp = self.google.app()
        self.kms: Kms = kms_from_settings(app.state.settings)
        self.store = MemoryObjectStore()
        self.connection_id: uuid.UUID | None = None

    async def connect(self) -> Connected:
        browser = Browser(self.google)
        done = await connect_mailbox(
            self.app.state.sessionmaker,
            self.kms,
            self.gmail_app,
            self.tenant_id,
            MAILBOX.upper(),
            TOPIC,
            open_browser=browser,
            timeout_s=10,
        )
        await browser.done()
        self.connection_id = done.connection_id
        return done

    @property
    def ref(self) -> MailSyncRef:
        return MailSyncRef(str(self.tenant_id), str(self.connection_id))

    def activities(self) -> MailActivities:
        return MailActivities(
            self.app.state.sessionmaker,
            self.store,
            RateLimiter(self.app.state.redis),
            allow_fake=False,
            fetch_rule=Rule("M1 gmail-fetch", 1000, 60),
            kms=self.kms,
            gmail=self.gmail_app,
        )

    async def rows(self, sql: str, **params: object) -> list[Any]:
        async with tenant_transaction(self.app.state.sessionmaker, self.tenant_id) as s:
            return list((await s.execute(text(sql), params)).all())

    async def one(self, sql: str, **params: object) -> Any:
        (row,) = await self.rows(sql, **params)
        return row


async def _new_tenant(app: FastAPI) -> uuid.UUID:
    tid = uuid.uuid4()
    async with tenant_transaction(app.state.sessionmaker, tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s)"),
            {"i": tid, "s": f"gm-{tid.hex[:8]}"},
        )
    return tid


@pytest.fixture
async def gm() -> AsyncIterator[Gmail]:
    async with running_app() as app:
        await app.state.redis.flushdb()
        g = Gmail(app, await _new_tenant(app))
        yield g
        await drop_tenant(app, g.tenant_id, TABLES)
        await app.state.redis.flushdb()


# ================================================================== connecting
async def test_connect_seals_the_token_and_starts_at_the_watch(gm: Gmail) -> None:
    gm.google.deliver(_mail(1))  # already in the inbox: must never be read
    done = await gm.connect()
    assert done.reconnected is False and done.history_id == "1001"

    row = await gm.one(
        "SELECT kind, status, config, cursor, secret_ciphertext, wrapped_data_key, kms_key_id"
        " FROM connections"
    )
    assert (row.kind, row.status) == ("gmail", "active")
    assert row.config == {
        "url": "https://gmail.googleapis.com",
        "mailbox": MAILBOX,
        "pubsub_topic": TOPIC,
        # 6.6: what the owner granted (the fake Google grants read only here: never sends).
        "scopes": [GMAIL_READONLY],
    }
    assert row.cursor == {"history_id": "1001"}
    (refresh,) = gm.google.refresh_tokens
    assert refresh.encode() not in bytes(row.secret_ciphertext)
    assert refresh not in str(row.config)
    sub = await gm.one("SELECT provider, external_id FROM webhook_subscriptions")
    assert (sub.provider, sub.external_id) == ("gmail", MAILBOX)

    audit = await gm.one("SELECT action, details::text AS d FROM audit_log")
    assert audit.action == "connection.connected"
    assert refresh not in audit.d and "ya29." not in audit.d

    async with tenant_transaction(gm.app.state.sessionmaker, gm.tenant_id) as s:
        from cashflow.db.models.integrations import Connection

        connection = await s.get(Connection, done.connection_id)
        assert connection is not None and read_secret(gm.kms, connection) == refresh


async def test_another_tenant_cannot_see_the_connection(gm: Gmail) -> None:
    await gm.connect()
    other = await _new_tenant(gm.app)
    try:
        async with tenant_transaction(gm.app.state.sessionmaker, other) as s:
            seen = (await s.execute(text("SELECT count(*) FROM connections"))).scalar_one()
            assert seen == 0
            with pytest.raises(PermanentConnectorError, match="no connection"):
                await open_mailbox_connector(
                    s, gm.connection_id or uuid.uuid4(), kms=gm.kms, gmail=gm.gmail_app
                )
    finally:
        await drop_tenant(gm.app, other, TABLES)


async def test_opening_a_gmail_connection_needs_our_oauth_client(gm: Gmail) -> None:
    await gm.connect()
    assert gm.connection_id is not None
    async with tenant_transaction(gm.app.state.sessionmaker, gm.tenant_id) as s:
        with pytest.raises(PermanentConnectorError, match="GMAIL_OAUTH_CLIENT_ID"):
            await open_mailbox_connector(s, gm.connection_id, kms=gm.kms)
        opened = await open_mailbox_connector(s, gm.connection_id, kms=gm.kms, gmail=gm.gmail_app)
    assert isinstance(opened, GmailMailbox)
    await opened.aclose()


@pytest.mark.parametrize("with_send", [True, False])
async def test_a_mailbox_sends_only_when_its_owner_granted_send(gm: Gmail, with_send: bool) -> None:
    """6.6: the granted scopes are stored at connect; the opened mailbox sends through
    `users.messages.send` only with gmail.send, else refuses (the reply waits for a person)."""
    if with_send:
        gm.google.granted_scope = f"{GMAIL_READONLY} {GMAIL_SEND}"
    await gm.connect()
    assert gm.connection_id is not None
    mail = OutboundEmail("0193a000-0000-7000-8000-00000000b001", "ap@alnoor.example.com", "CN", "x")
    async with tenant_transaction(gm.app.state.sessionmaker, gm.tenant_id) as s:
        opened = await open_mailbox_connector(s, gm.connection_id, kms=gm.kms, gmail=gm.gmail_app)
    try:
        if with_send:
            assert (await opened.send(mail)).created and len(gm.google.sent) == 1
            assert not (await opened.send(mail)).created  # a retry: found, not sent again
        else:
            with pytest.raises(MailboxSendNotAllowed):
                await opened.send(mail)
    finally:
        await opened.aclose()
    assert len(gm.google.sent) == (1 if with_send else 0)


async def test_the_demo_fake_mailbox_becomes_the_real_one_and_starts_fresh(gm: Gmail) -> None:
    async with tenant_transaction(gm.app.state.sessionmaker, gm.tenant_id) as s:
        fake = await create_connection(
            s,
            gm.kms,
            tenant_id=gm.tenant_id,
            kind=ConnectionKind.GMAIL,
            display_name="AR mailbox",
            config={"url": "fake://corpus", "mailbox": MAILBOX},
            secret=None,
        )
        await s.execute(
            text('UPDATE connections SET cursor = \'{"history_id": "110"}\' WHERE id = :i'),
            {"i": fake.id},
        )
    done = await gm.connect()
    assert done.connection_id == fake.id and done.reconnected is True
    row = await gm.one("SELECT cursor, config->>'url' AS url FROM connections")
    assert row.cursor == {"history_id": "1000"} and row.url == "https://gmail.googleapis.com"


# ================================================================== the sync
@activity.defn(name="classify_email")
async def _no_classifier(ref: EmailToClassify) -> ClassifiedEmail:
    return ClassifiedEmail(ref.email_id, "unchanged")  # the classifier is 3.2's own test


async def test_a_sync_reads_only_mail_after_the_connection(gm: Gmail) -> None:
    old = [gm.google.deliver(_mail(i)) for i in range(2)]
    await gm.connect()
    new = [gm.google.deliver(_mail(i)) for i in range(10, 13)]
    async with await WorkflowEnvironment.start_time_skipping() as env, AsyncExitStack() as stack:
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.WF_QUEUE, workflows=[MailboxSync, EmailIngest])
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.IO_QUEUE, activities=gm.activities().all())
        )
        await stack.enter_async_context(
            Worker(env.client, task_queue=p.LLM_QUEUE, activities=[_no_classifier])
        )
        summary = await env.client.execute_workflow(
            MailboxSync.run, gm.ref, id=f"gmail-sync-{uuid.uuid4()}", task_queue=p.WF_QUEUE
        )
        for message_id in new:
            await env.client.get_workflow_handle(
                email_workflow_id(str(gm.tenant_id), str(gm.connection_id), message_id)
            ).result()
    assert summary.children_started == 3
    stored = await gm.rows("SELECT provider_message_id FROM email_messages")
    assert {r.provider_message_id for r in stored} == set(new)
    assert not set(old) & {r.provider_message_id for r in stored}
    assert len(gm.store.objects) == 3
    cursor = await gm.one("SELECT cursor->>'history_id' AS h FROM connections")
    assert cursor.h == str(gm.google.history_id)
    assert gm.google.calls["token"] == 1  # one access token for the whole sync


# ================================================================== failures
async def _list(gm: Gmail) -> MailPage:
    page: MailPage = await ActivityEnvironment().run(gm.activities().mail_list_new, gm.ref)
    return page


async def test_an_expired_authorization_opens_one_task_however_often(gm: Gmail) -> None:
    await gm.connect()
    gm.google.revoke_all()  # revoked, or Google's 7-day Testing-status expiry
    for _ in range(3):  # the cached token gets a 401, the refresh an invalid_grant
        with pytest.raises(ApplicationError) as caught:
            await _list(gm)
        assert caught.value.type == "PermanentConnectorError" and caught.value.non_retryable
    row = await gm.one("SELECT status, last_error FROM connections")
    assert (row.status, row.last_error) == ("error", "gmail authorization expired: reconnect")
    tasks = await gm.rows("SELECT kind, status, assignee_role, details FROM ar_tasks")
    assert len(tasks) == 1
    assert (tasks[0].kind, tasks[0].status, tasks[0].assignee_role) == (
        "manual_action",
        "open",
        "tenant_admin",
    )
    assert tasks[0].details["reason"] == "mailbox_reauth_required"

    # Reconnecting: active again, the task closed, the cursor kept (no mail skipped).
    before = await gm.one("SELECT cursor FROM connections")
    gm.google.deliver(_mail(5))
    done = await gm.connect()
    assert done.reconnected is True
    row = await gm.one("SELECT status, last_error, cursor FROM connections")
    assert (row.status, row.last_error, row.cursor) == ("active", None, before.cursor)
    assert (await gm.one("SELECT status FROM ar_tasks")).status == "done"
    page = await _list(gm)
    assert len(page.message_ids) == 1


async def test_an_expired_history_position_restarts_from_now_with_a_task(gm: Gmail) -> None:
    await gm.connect()  # the cursor starts at 1000
    for i in range(3):
        gm.google.deliver(_mail(i))
    gm.google.oldest_history = gm.google.history_id  # Google forgot everything before now
    page = await _list(gm)
    assert page.message_ids == [] and page.cursor == str(gm.google.history_id)
    assert page.more is False
    row = await gm.one("SELECT cursor->>'history_id' AS h FROM connections")
    assert row.h == str(gm.google.history_id)
    task = await gm.one("SELECT title, details FROM ar_tasks")
    assert task.details["reason"] == "mailbox_history_expired"
    assert task.details["expired_cursor"] == "1000"
    assert "may need a manual check" in task.title
    assert len(gm.google.watches) == 2  # the connect's watch, and a fresh one
    # The next run reads normally from the new position: one task only.
    gm.google.deliver(_mail(9))
    assert len((await _list(gm)).message_ids) == 1
    assert len(await gm.rows("SELECT id FROM ar_tasks")) == 1


async def test_disconnect_stops_the_watch_and_forgets_the_token(gm: Gmail) -> None:
    await gm.connect()
    done = await disconnect_mailboxes(gm.app.state.sessionmaker, gm.kms, gm.gmail_app, gm.tenant_id)
    assert done == [(MAILBOX, True)] and gm.google.calls["stop"] == 1
    row = await gm.one("SELECT status, secret_ciphertext FROM connections")
    assert (row.status, row.secret_ciphertext) == ("disabled", None)
    assert await gm.rows("SELECT id FROM webhook_subscriptions") == []
    actions = [r.action for r in await gm.rows("SELECT action FROM audit_log ORDER BY seq")]
    assert actions == ["connection.connected", "connection.disconnected"]
