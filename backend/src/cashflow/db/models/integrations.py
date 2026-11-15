"""Connections to the tenant's outside systems (docs/BLUEPRINT.md section 5.1).

One row per system a tenant connects: their Odoo, their bank SFTP, their mailbox. The
secret (API key, password) is stored **envelope-encrypted** (`cashflow.security.envelope`):
never in plain text, never returned by the API. The sync cursor lives here too, because each
scheduled sync is a new workflow and must know where the last one stopped.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import CheckConstraint, LargeBinary, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, Timestamp, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import ConnectionKind, ConnectionStatus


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
    # Where the last sync stopped, per entity: {"customers": "<iso time>", "invoices": ...}
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[Timestamp | None]
