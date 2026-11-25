"""Connections to the tenant's outside systems and their webhooks (docs/BLUEPRINT.md 5.2).

One row per system a tenant connects: their Odoo, their bank SFTP, their mailbox. The
secret (API key, password) is stored **envelope-encrypted** (`cashflow.security.envelope`):
never in plain text, never returned by the API. The sync cursor lives here too, because each
scheduled sync is a new workflow and must know where the last one stopped.

A mailbox (phase 3.1) also has a push **subscription** at its provider (a Gmail watch, a
Graph subscription), renewed daily, and every push we accept leaves a **receipt**, so the
same notification delivered twice is handled once.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, Timestamp, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import ConnectionKind, ConnectionStatus, MailProvider

SHA256_HEX = "'^[0-9a-f]{64}$'"


class Connection(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "kind", "display_name"),
        CheckConstraint("length(display_name) BETWEEN 1 AND 100", name="display_name_length"),
        # A secret is all three parts or none (a connection without a secret, e.g. a folder).
        CheckConstraint(
            "(secret_ciphertext IS NULL) = (wrapped_data_key IS NULL)"
            " AND (secret_ciphertext IS NULL) = (kms_key_id IS NULL)",
            name="secret_parts_together",
        ),
        CheckConstraint(
            "(status = 'error') = (last_error IS NOT NULL)", name="error_has_a_message"
        ),
    )

    kind: Mapped[ConnectionKind] = mapped_column(db_enum(ConnectionKind, "connection_kind"))
    display_name: Mapped[str] = mapped_column(Text)
    # Non-secret settings only: URL, database name, mailbox address, SFTP path.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    wrapped_data_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    kms_key_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[ConnectionStatus] = mapped_column(
        db_enum(ConnectionStatus, "connection_status"),
        server_default=ConnectionStatus.ACTIVE.value,
    )
    last_synced_at: Mapped[Timestamp | None]
    # Where the last sync stopped, per entity: {"customers": "<iso time>", "invoices": ...};
    # a mailbox: {"history_id": "<provider position>"} (3.1a).
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[Timestamp | None]


class WebhookSubscription(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    """A mailbox's push subscription at its provider (phase 3.1a): one per connection.

    Gmail: a `users.watch` on the mailbox (`external_id` = the mailbox; a watch has no id of
    its own), valid at most 7 days, so `MailSubscriptionRenew` renews it daily. Graph (M365):
    the `subscriptionId`, and `client_state_hash` = SHA-256 of the secret it echoes back.
    Unique per tenant, not globally (BLUEPRINT says `UNIQUE(provider, external_id)`): under
    RLS a global key would let one tenant's row block another's insert, and reveal it exists.
    """

    __tablename__ = "webhook_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "connection_id"),  # one live subscription per mailbox
        UniqueConstraint("tenant_id", "provider", "external_id"),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["connections.tenant_id", "connections.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("length(external_id) BETWEEN 1 AND 500", name="external_id_length"),
        CheckConstraint(
            f"client_state_hash IS NULL OR client_state_hash ~ {SHA256_HEX}",
            name="client_state_hash_format",
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    provider: Mapped[MailProvider] = mapped_column(db_enum(MailProvider, "mail_provider"))
    external_id: Mapped[str] = mapped_column(Text)
    client_state_hash: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[Timestamp]


class WebhookReceipt(TenantFk, Base):
    """One row per push notification accepted (phase 3.1a). `notification_id` is the
    provider's id for the delivery (Pub/Sub `messageId`): the same push delivered again finds
    its row and is ignored. Keyed per tenant like every tenant table (BLUEPRINT: `PK(provider,
    notification_id)`): the tenant is known before the insert, from the mailbox lookup."""

    __tablename__ = "webhook_receipts"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "provider", "notification_id"),
        CheckConstraint("length(notification_id) BETWEEN 1 AND 200", name="notification_id_length"),
    )

    provider: Mapped[MailProvider] = mapped_column(db_enum(MailProvider, "mail_provider"))
    notification_id: Mapped[str] = mapped_column(Text)
    received_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
