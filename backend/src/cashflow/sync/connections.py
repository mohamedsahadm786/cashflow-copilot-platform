"""Creating connections and opening them (docs/BLUEPRINT.md section 5.2): ERPs, CRMs, mailboxes.

The secret goes in once, sealed (`cashflow.security.envelope`), and comes out only here, in
memory, to build a connector. It is never logged, never returned by an API.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import ErpConnector, PermanentConnectorError
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.mail.base import MailboxConnector, Subscription
from cashflow.connectors.mail.fake import FakeMailbox
from cashflow.connectors.mail.gmail import GMAIL_API, GMAIL_SEND, GmailApp, GmailMailbox
from cashflow.connectors.odoo import OdooConnector
from cashflow.connectors.salesforce import API_VERSION, SalesforceClient, SalesforceConnector
from cashflow.connectors.salesforce.fake import (
    FAKE_CLIENT_ID,
    FAKE_CLIENT_SECRET,
    FAKE_DOMAIN,
    FakeSalesforce,
)
from cashflow.db.enums import ConnectionKind, ConnectionStatus, MailProvider
from cashflow.db.models.integrations import Connection, WebhookSubscription
from cashflow.security.envelope import Kms, Sealed, context_for, open_sealed, seal

# Where the fake mailbox "sends" (git-ignored `var/`): `var/sent_mail/{tenant id}/`.
SENT_MAIL_ROOT = REPO_ROOT / "var" / "sent_mail"


async def create_connection(
    s: AsyncSession,
    kms: Kms,
    *,
    tenant_id: uuid.UUID,
    kind: ConnectionKind,
    display_name: str,
    config: dict[str, Any],
    secret: str | None,
) -> Connection:
    sealed = seal(kms, secret, context_for(tenant_id, kind.value)) if secret else None
    connection = Connection(
        tenant_id=tenant_id,
        kind=kind,
        display_name=display_name,
        config=config,
        secret_ciphertext=sealed.ciphertext if sealed else None,
        wrapped_data_key=sealed.wrapped_data_key if sealed else None,
        kms_key_id=sealed.kms_key_id if sealed else None,
    )
    s.add(connection)
    await s.flush()
    return connection


def read_secret(kms: Kms, connection: Connection) -> str:
    if (
        connection.secret_ciphertext is None
        or connection.wrapped_data_key is None
        or connection.kms_key_id is None
    ):
        raise PermanentConnectorError(f"connection {connection.id} has no secret")
    sealed = Sealed(
        connection.secret_ciphertext, connection.wrapped_data_key, connection.kms_key_id
    )
    return open_sealed(kms, sealed, context_for(connection.tenant_id, connection.kind.value))


async def open_erp_connector(
    s: AsyncSession, kms: Kms, connection_id: uuid.UUID, *, allow_fake: bool = False
) -> ErpConnector:
    """Build the ERP connector for a connection (RLS: only the session's tenant can see it).

    `fake://corpus` is the demo tenant's ERP (the corpus in memory, `FakeErpConnector`), so
    the scheduled sync runs on a laptop with no Odoo. It is refused unless `allow_fake`
    (the worker passes `app_env != prod`)."""
    connection = (
        await s.execute(select(Connection).where(Connection.id == connection_id))
    ).scalar_one_or_none()
    if connection is None:
        raise PermanentConnectorError(f"no connection {connection_id}")
    if connection.status is ConnectionStatus.DISABLED:
        raise PermanentConnectorError(f"connection {connection_id} is disabled")
    if connection.kind is not ConnectionKind.ODOO:
        raise PermanentConnectorError(f"connection {connection_id} is not an ERP")
    url = connection.config["url"]
    if url.startswith("fake://"):
        if not allow_fake:
            raise PermanentConnectorError("a fake ERP connection outside dev/test")
        return FakeErpConnector()
    return OdooConnector.connect(url, connection.config["database"], read_secret(kms, connection))


async def open_crm_connector(
    s: AsyncSession,
    kms: Kms,
    connection_id: uuid.UUID,
    *,
    allow_fake: bool = False,
    today: dt.date | None = None,
) -> SalesforceConnector:
    """Build the CRM connector for a SALESFORCE connection (RLS applies, as above).

    - `{"url": "fake://corpus"}`: the demo org of `corpus/crm/salesforce_seed.json` in memory
      (`FakeSalesforce`, its dates moved to `today`), refused unless `allow_fake`;
    - `{"domain", "client_id", "api_version", "multi_currency", "corporate_currency"}`
      (written by `make crm-connect`): the real org, with the client secret opened by the
      KMS here, in memory only."""
    connection = (
        await s.execute(select(Connection).where(Connection.id == connection_id))
    ).scalar_one_or_none()
    if connection is None:
        raise PermanentConnectorError(f"no connection {connection_id}")
    if connection.status is ConnectionStatus.DISABLED:
        raise PermanentConnectorError(f"connection {connection_id} is disabled")
    if connection.kind is not ConnectionKind.SALESFORCE:
        raise PermanentConnectorError(f"connection {connection_id} is not a CRM")
    config = connection.config
    if str(config.get("url", "")).startswith("fake://"):
        if not allow_fake:
            raise PermanentConnectorError("a fake CRM connection outside dev/test")
        org = FakeSalesforce.from_seed(today or dt.datetime.now(dt.UTC).date())
        client = SalesforceClient(
            FAKE_DOMAIN, FAKE_CLIENT_ID, FAKE_CLIENT_SECRET, transport=org.transport()
        )
        return SalesforceConnector(client, multi_currency=True, corporate_currency="AED")
    client = SalesforceClient(
        str(config["domain"]),
        str(config["client_id"]),
        read_secret(kms, connection),
        api_version=str(config.get("api_version", API_VERSION)),
    )
    currency = config.get("corporate_currency")
    return SalesforceConnector(
        client,
        multi_currency=bool(config.get("multi_currency", False)),
        corporate_currency=currency if isinstance(currency, str) else None,
    )


MAIL_KINDS = frozenset({ConnectionKind.GMAIL, ConnectionKind.M365})

# A mailbox connection with `"inbound": false` in its config **only sends** (3.10): no sync
# schedule, no watch renewal, and `mail_list_new` lists nothing for it, so nothing it holds is
# ever fetched or sent to a model. It still sends replies (`mailbox_opener`). The live Demo 3
# keeps the seeded fake mailbox this way: its outbox (`var/sent_mail/`) is where an approved
# reply goes while the real Gmail mailbox can only read (gmail.send is M4), and the 110
# corpus emails in it are never synced with live models. Absent (every other connection) =
# the mailbox receives, as before.
INBOUND_KEY = "inbound"


def receives_mail(config: Mapping[str, Any]) -> bool:
    """False only for an explicit `"inbound": false` (a send-only mailbox)."""
    return config.get(INBOUND_KEY, True) is not False


def receives_mail_sql() -> ColumnElement[bool]:
    """The same rule in SQL (`config->>'inbound'` is 'false' only for that JSON value)."""
    inbound: ColumnElement[bool] = Connection.config[INBOUND_KEY].astext.is_distinct_from("false")
    return inbound


async def open_mailbox_connector(
    s: AsyncSession,
    connection_id: uuid.UUID,
    *,
    allow_fake: bool = False,
    kms: Kms | None = None,
    gmail: GmailApp | None = None,
    sent_mail_root: Path = SENT_MAIL_ROOT,
) -> MailboxConnector:
    """Build the mailbox connector for a GMAIL or M365 connection (RLS applies, as above).

    - `{"url": "fake://corpus", "mailbox": "ar@..."}`: the demo tenant's mailbox (the corpus
      emails, `FakeMailbox`), refused unless `allow_fake` (the worker passes
      `app_env != prod`);
    - `{"url": "https://gmail.googleapis.com", "mailbox": ..., "pubsub_topic": ...,
      "scopes": [...]}` (3.1b, written by `make gmail-connect` or, 6.6, the web connect):
      `GmailMailbox`, with the refresh token opened by the KMS here, in memory only, and our
      OAuth client (`gmail`, from the settings); it sends only if "scopes" has gmail.send;
    - Microsoft 365: designed, not built yet."""
    connection = (
        await s.execute(select(Connection).where(Connection.id == connection_id))
    ).scalar_one_or_none()
    if connection is None:
        raise PermanentConnectorError(f"no connection {connection_id}")
    if connection.status is ConnectionStatus.DISABLED:
        raise PermanentConnectorError(f"connection {connection_id} is disabled")
    if connection.kind not in MAIL_KINDS:
        raise PermanentConnectorError(f"connection {connection_id} is not a mailbox")
    mailbox = connection.config.get("mailbox")
    if not isinstance(mailbox, str) or "@" not in mailbox:
        raise PermanentConnectorError(f"connection {connection_id} has no mailbox address")
    url = str(connection.config.get("url", ""))
    if url.startswith("fake://"):
        if not allow_fake:
            raise PermanentConnectorError("a fake mailbox connection outside dev/test")
        # 3.7: what the demo "sends" lands here, one folder per tenant.
        return FakeMailbox(mailbox, sent_dir=sent_mail_root / str(connection.tenant_id))
    if connection.kind is ConnectionKind.GMAIL:
        if url.rstrip("/") != GMAIL_API:
            raise PermanentConnectorError(f"connection {connection_id}: not a gmail url")
        if gmail is None:
            raise PermanentConnectorError("GMAIL_OAUTH_CLIENT_ID/_SECRET are not configured")
        if kms is None:
            raise PermanentConnectorError("no KMS to open the mailbox's token")
        topic = connection.config.get("pubsub_topic")
        scopes = connection.config.get("scopes")
        return GmailMailbox(
            gmail,
            mailbox,
            read_secret(kms, connection),
            topic if isinstance(topic, str) else None,
            # 6.6: sends only when the owner's consent included gmail.send (stored at connect).
            can_send=isinstance(scopes, list) and GMAIL_SEND in scopes,
        )
    raise PermanentConnectorError("the m365 connector is designed, not built yet")


async def record_subscription(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    kind: ConnectionKind,
    sub: Subscription,
) -> bool:
    """Store a mailbox's watch (one row per connection, updated in place) and, **if the
    connection has no cursor yet**, start the cursor at the watch's position (3.1b).

    This is what keeps the old inbox out: a new Gmail connection starts reading at the
    `historyId` of its first watch, never at the beginning. A later watch (the daily renewal,
    a reconnect) never moves an existing cursor: mail between the old position and now is
    still read. Returns True when the cursor was set."""
    values = {
        "provider": MailProvider(kind.value),
        "external_id": sub.external_id,
        "client_state_hash": sub.client_state_hash,
        "expires_at": sub.expires_at,
    }
    await s.execute(
        insert(WebhookSubscription)
        .values(tenant_id=tenant_id, connection_id=connection_id, **values)
        .on_conflict_do_update(
            index_elements=["tenant_id", "connection_id"],
            set_={**values, "updated_at": text("now()")},
        )
    )
    if sub.start_cursor is None or not sub.start_cursor.isdecimal():
        return False
    result = await s.execute(_START_CURSOR, {"h": sub.start_cursor, "c": connection_id})
    return bool(getattr(result, "rowcount", 0))


_START_CURSOR = text(
    """
    UPDATE connections
    SET cursor = jsonb_set(cursor, '{history_id}', to_jsonb(CAST(:h AS text))),
        updated_at = now()
    WHERE id = :c AND cursor->>'history_id' IS NULL
    """
)
