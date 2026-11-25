"""Creating connections and opening them (docs/BLUEPRINT.md section 5.2): ERPs and mailboxes.

The secret goes in once, sealed (`cashflow.security.envelope`), and comes out only here, in
memory, to build a connector. It is never logged, never returned by an API.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.connectors.base import ErpConnector, PermanentConnectorError
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.mail.base import MailboxConnector
from cashflow.connectors.mail.fake import FakeMailbox
from cashflow.connectors.odoo import OdooConnector
from cashflow.db.enums import ConnectionKind, ConnectionStatus
from cashflow.db.models.integrations import Connection
from cashflow.security.envelope import Kms, Sealed, context_for, open_sealed, seal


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


MAIL_KINDS = frozenset({ConnectionKind.GMAIL, ConnectionKind.M365})


async def open_mailbox_connector(
    s: AsyncSession, connection_id: uuid.UUID, *, allow_fake: bool = False
) -> MailboxConnector:
    """Build the mailbox connector for a GMAIL or M365 connection (RLS applies, as above).

    `{"url": "fake://corpus", "mailbox": "ar@..."}` is the demo tenant's mailbox (the 70
    corpus emails, `FakeMailbox`), refused unless `allow_fake` (the worker passes
    `app_env != prod`). The real Gmail connector arrives in 3.1b; Microsoft 365 after it."""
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
    if str(connection.config.get("url", "")).startswith("fake://"):
        if not allow_fake:
            raise PermanentConnectorError("a fake mailbox connection outside dev/test")
        return FakeMailbox(mailbox)
    if connection.kind is ConnectionKind.GMAIL:
        raise PermanentConnectorError("gmail connector arrives in 3.1b")
    raise PermanentConnectorError("the m365 connector is designed, not built yet")
