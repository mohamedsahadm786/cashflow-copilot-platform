"""Debezium's read right on the outbox, granted by the table's owner (phase 6.2b, ADR-038).

`cashflow_debezium` (LOGIN REPLICATION, nothing else) needs CONNECT on the database, USAGE on
`public` and SELECT on `outbox` (BLUEPRINT 4.1; ADR-033). On Compose a superuser script grants
them after the migrations (`deploy/compose/postgres/create-debezium-role.sh`). On Kubernetes
and on a managed database the role is made by the platform (CloudNativePG's declarative
`managed.roles`; on RDS / Azure the bootstrap with `rds_replication` / `REPLICATION`) before
the app is installed, and **the migrator, who owns the database, `public` and `outbox`,
grants exactly these three rights**: no superuser at deploy time, the same SQL everywhere.

Only when the role exists: a Postgres-only install (the BYOC default) has no Debezium and
gets no grant. An install that turns Kafka mode on later runs the same three GRANTs (runbook
docs/runbooks/k3d-events.md) or `downgrade 0027` + `upgrade head`.

Revision ID: 0028
Revises: 0027
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0028"
down_revision: str | Sequence[str] | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "cashflow_debezium"


def upgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
            EXECUTE format('GRANT CONNECT ON DATABASE %I TO {ROLE}', current_database());
            GRANT USAGE ON SCHEMA public TO {ROLE};
            GRANT SELECT ON TABLE outbox TO {ROLE};
          END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN
            REVOKE SELECT ON TABLE outbox FROM {ROLE};
          END IF;
        END
        $$
        """
    )
