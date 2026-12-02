"""The Postgres-mode claim returns each event's `schema_version` (phase 5.4, ADR-035).

Consumers upcast an older payload to its type's current version before handling it, in both
modes. Kafka mode reads the version from the envelope; the Postgres road reads it from the
outbox row, through `event_deliveries_claim` (0008), which now also returns
`outbox.schema_version`. A function's result type can't be changed in place, so it is dropped
and created again (as its owner, `cashflow_lookup`, like 0008's downgrade), with the same body
plus the column, and `cashflow_lookup` gets SELECT on that one more column.

Revision ID: 0027
Revises: 0026
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | Sequence[str] | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIGNATURE = "event_deliveries_claim(text, integer, integer)"

BODY = """
        CREATE FUNCTION event_deliveries_claim(p_consumer text, p_limit integer, p_lease_s integer)
        RETURNS TABLE (event_id uuid, tenant_id uuid, event_type text, payload jsonb,
                       attempts integer{extra_column})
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
            SELECT c.event_id, c.tenant_id, o.event_type, o.payload, c.attempts{extra_select}
            FROM claimed AS c JOIN public.outbox AS o ON o.id = c.event_id
        $$
"""
NEW = BODY.format(
    extra_column=",\n                       schema_version integer",
    extra_select=", o.schema_version",
)
OLD = BODY.format(extra_column="", extra_select="")


def _replace(sql: str) -> None:
    op.execute("SET LOCAL ROLE cashflow_lookup")  # only the owner can drop it (see 0002)
    op.execute(f"DROP FUNCTION {SIGNATURE}")
    op.execute("RESET ROLE")
    op.execute(sql)
    op.execute(f"ALTER FUNCTION {SIGNATURE} OWNER TO cashflow_lookup")
    op.execute(f"REVOKE ALL ON FUNCTION {SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO cashflow_app")


def upgrade() -> None:
    op.execute("GRANT SELECT (schema_version) ON outbox TO cashflow_lookup")
    _replace(NEW)


def downgrade() -> None:
    _replace(OLD)
    op.execute("REVOKE SELECT (schema_version) ON outbox FROM cashflow_lookup")
