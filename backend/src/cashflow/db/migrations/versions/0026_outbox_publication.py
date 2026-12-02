"""The outbox's logical-replication publication, for Debezium (phase 5.2, ADR-033).

`cashflow_outbox` publishes **only the outbox table, and only its INSERTs**
(`publish = 'insert'`). So the Postgres poller's `UPDATE … SET dispatched_at` and a later
cleanup `DELETE` never reach Kafka: one row, one message. Debezium is configured with
`publication.autocreate.mode = disabled`, so its database role needs no ownership and no
CREATE right (least privilege: REPLICATION + SELECT on `outbox`, see
`deploy/compose/postgres/create-debezium-role.sh`).

Harmless without Kafka: a publication is only a catalogue entry until a replication slot
reads it. It needs `wal_level = logical` only to be *read* (Postgres warns otherwise, and the
Compose Postgres runs with `logical` since 5.2). The migrator owns the outbox and the
database, which is what CREATE PUBLICATION … FOR TABLE needs.

Revision ID: 0026
Revises: 0025
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0026"
down_revision: str | Sequence[str] | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PUBLICATION = "cashflow_outbox"


def upgrade() -> None:
    op.execute(f"CREATE PUBLICATION {PUBLICATION} FOR TABLE outbox WITH (publish = 'insert')")


def downgrade() -> None:
    op.execute(f"DROP PUBLICATION IF EXISTS {PUBLICATION}")
