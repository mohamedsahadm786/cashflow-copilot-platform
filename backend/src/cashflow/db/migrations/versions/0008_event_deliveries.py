"""event_deliveries + the two cross-tenant functions of the Postgres-mode event bus.

docs/BLUEPRINT.md 5.x (ledger), 4.3 and 10.3 (approved 19 Nov 2026):
- `event_deliveries`: one row per consumer per event. A tenant table like every other
  (forced RLS, `tenant_isolation`): a consumer updates its row inside the event's tenant.
- The poller and the consumers must see **every** tenant's rows, so they go through two
  SECURITY DEFINER functions owned by `cashflow_lookup` (NOLOGIN, BYPASSRLS), with column
  grants for just what they touch. `cashflow_app` keeps no BYPASSRLS.

  outbox_dispatch(limit, routes)      undispatched events (SKIP LOCKED) → a delivery per
                                      consumer that wants the event type → dispatched_at.
                                      One statement: nothing is locked between round trips.
  event_deliveries_claim(consumer, limit, lease_s)
                                      a consumer's due pending rows (SKIP LOCKED) → attempts+1
                                      and leased for lease_s → returned with the event.

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"

FUNCTIONS = {
    "outbox_dispatch(integer, jsonb)": """
        CREATE FUNCTION outbox_dispatch(p_limit integer, p_routes jsonb)
        RETURNS integer
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            WITH batch AS (
                SELECT o.id, o.tenant_id, o.event_type
                FROM public.outbox AS o
                WHERE o.dispatched_at IS NULL
                ORDER BY o.occurred_at, o.id
                LIMIT p_limit
                FOR UPDATE SKIP LOCKED      -- a second poller takes other rows, never these
            ), deliveries AS (
                INSERT INTO public.event_deliveries (tenant_id, consumer, event_id)
                SELECT b.tenant_id, r.consumer, b.id
                FROM batch AS b
                CROSS JOIN LATERAL jsonb_array_elements_text(
                    COALESCE(p_routes -> b.event_type, '[]'::jsonb)) AS r(consumer)
                ON CONFLICT DO NOTHING
            ), marked AS (
                UPDATE public.outbox AS o SET dispatched_at = now()
                FROM batch AS b WHERE o.id = b.id
                RETURNING 1
            )
            SELECT count(*)::integer FROM marked
        $$
    """,
    "event_deliveries_claim(text, integer, integer)": """
        CREATE FUNCTION event_deliveries_claim(p_consumer text, p_limit integer, p_lease_s integer)
        RETURNS TABLE (event_id uuid, tenant_id uuid, event_type text, payload jsonb,
                       attempts integer)
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            WITH picked AS (
                SELECT d.consumer, d.event_id
                FROM public.event_deliveries AS d
                WHERE d.consumer = p_consumer AND d.status = 'pending'
                  AND d.next_attempt_at <= now()
                ORDER BY d.next_attempt_at, d.event_id
                LIMIT p_limit
                FOR UPDATE SKIP LOCKED
            ), claimed AS (
                UPDATE public.event_deliveries AS d
                SET attempts = d.attempts + 1,
                    next_attempt_at = now() + make_interval(secs => p_lease_s)
                FROM picked AS p
                WHERE d.consumer = p.consumer AND d.event_id = p.event_id
                RETURNING d.event_id, d.tenant_id, d.attempts
            )
            SELECT c.event_id, c.tenant_id, o.event_type, o.payload, c.attempts
            FROM claimed AS c JOIN public.outbox AS o ON o.id = c.event_id
        $$
    """,
}

# What the BYPASSRLS owner may touch: these columns and nothing else.
GRANTS = (
    "GRANT SELECT (id, tenant_id, event_type, payload, occurred_at, dispatched_at),"
    " UPDATE (dispatched_at) ON outbox TO cashflow_lookup",
    "GRANT SELECT (consumer, event_id, tenant_id, status, attempts, next_attempt_at),"
    " INSERT (tenant_id, consumer, event_id), UPDATE (attempts, next_attempt_at)"
    " ON event_deliveries TO cashflow_lookup",
)
REVOKES = (
    "REVOKE ALL ON event_deliveries FROM cashflow_lookup",
    "REVOKE SELECT (id, tenant_id, event_type, payload, occurred_at, dispatched_at),"
    " UPDATE (dispatched_at) ON outbox FROM cashflow_lookup",
)


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True)


def upgrade() -> None:
    op.create_table(
        "event_deliveries",
        sa.Column("consumer", sa.Text(), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column(
            "status",
            _enum("delivery_status", "pending", "done", "dead"),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_event_deliveries_attempts_not_negative")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            ["outbox.tenant_id", "outbox.id"],
            name=op.f("fk_event_deliveries_tenant_id_event_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_event_deliveries_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("consumer", "event_id", name=op.f("pk_event_deliveries")),
    )
    op.create_index(
        op.f("ix_event_deliveries_tenant_id_event_id"),
        "event_deliveries",
        ["tenant_id", "event_id"],
        unique=False,
    )
    op.create_index(
        "ix_event_deliveries_due",
        "event_deliveries",
        ["consumer", "next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.execute("ALTER TABLE event_deliveries ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE event_deliveries FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON event_deliveries"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )
    for grant in GRANTS:
        op.execute(grant)
    for signature, sql in FUNCTIONS.items():
        op.execute(sql)
        op.execute(f"ALTER FUNCTION {signature} OWNER TO cashflow_lookup")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO cashflow_app")


def downgrade() -> None:
    op.execute("SET LOCAL ROLE cashflow_lookup")  # see 0002: only the owner can drop them
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("RESET ROLE")
    for revoke in REVOKES:
        op.execute(revoke)
    op.execute("DROP POLICY tenant_isolation ON event_deliveries")
    op.drop_index("ix_event_deliveries_due", table_name="event_deliveries")
    op.drop_index(op.f("ix_event_deliveries_tenant_id_event_id"), table_name="event_deliveries")
    op.drop_table("event_deliveries")
