"""E-invoicing (4.3, ADR-029): submissions, MLS status events, webhook receipts, a pause.

- **`einvoice_submissions`**: one row per PINT AE document handed to the tenant's ASP; the
  status follows the applied MLS code (CHECK `status_follows_code`); the one rejection task.
- **`einvoice_status_events`**: every MLS received, with its verdict (append-only).
- **`einvoice_webhook_receipts`**: `PK (tenant_id, webhook_id)`: each webhook id once.
- **`collection_cases.paused_reason`** gains `einvoice_rejected`.
- **Pre-tenant lookup `einvoice_find_connection(connection_id)`** (SECURITY DEFINER, owned
  by `cashflow_lookup`, as 0011): the webhook URL names the ASP connection; this returns
  its tenant only when it is an **active `asp`** connection of an **active** tenant. The
  tenant never comes from the body.

Every new table: forced RLS with the same `tenant_isolation` policy as the others.

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | Sequence[str] | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
NEW_TABLES = ("einvoice_submissions", "einvoice_status_events", "einvoice_webhook_receipts")
STATUSES = ("submitted", "received", "accepted", "rejected")
MLS_CODES = "('AB', 'AP', 'RE')"
REASON_CODES = "('BV', 'BW', 'FD', 'SV')"
VERDICTS = "('applied', 'stale', 'repeat', 'conflict')"
SHA256_HEX = "'^[0-9a-f]{64}$'"
PAUSE_CHECK = "ck_collection_cases_paused_reason"
PAUSES_BEFORE = ("dispute", "sales_hold", "promise_to_pay", "no_allowlisted_contact")
PAUSES_AFTER = (*PAUSES_BEFORE, "einvoice_rejected")

FUNCTIONS = {
    "einvoice_find_connection(uuid)": """
        CREATE FUNCTION einvoice_find_connection(p_connection_id uuid)
        RETURNS TABLE (tenant_id uuid, connection_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            -- Only an active ASP connection of an active tenant; nothing else is returned.
            SELECT c.tenant_id, c.id
            FROM public.connections AS c
            JOIN public.tenants AS t ON t.id = c.tenant_id
            WHERE c.id = p_connection_id
              AND c.kind = 'asp'
              AND c.status = 'active'
              AND t.status = 'active'
        $$
    """,
}


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def _fk(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{target}.tenant_id", f"{target}.id"],
        name=op.f(f"fk_{table}_tenant_id_{column}"),
    )


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id"), ondelete="RESTRICT"
    )


def _now(name: str, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=None if nullable else sa.text("now()"),
        nullable=nullable,
    )


def _pause_check(values: tuple[str, ...]) -> str:
    return "paused_reason IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    # ---------------------------------------------------------------- submissions
    t = "einvoice_submissions"
    op.create_table(
        t,
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("invoice_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("document_number", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                *STATUSES,
                name="einvoice_status",
                native_enum=False,
                create_constraint=True,
                length=max(len(s) for s in STATUSES),
            ),
            server_default="submitted",
            nullable=False,
        ),
        sa.Column("mls_code", sa.Text(), nullable=True),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.Column("reason_text", sa.Text(), nullable=True),
        sa.Column("xml_sha256", sa.Text(), nullable=False),
        _now("submitted_at"),
        _now("received_at", nullable=True),
        _now("decided_at", nullable=True),
        sa.Column("task_id", sa.UUID(), nullable=True),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "length(document_id) BETWEEN 1 AND 200", name=op.f(f"ck_{t}_document_id_length")
        ),
        sa.CheckConstraint(
            "length(document_number) BETWEEN 1 AND 100",
            name=op.f(f"ck_{t}_document_number_length"),
        ),
        sa.CheckConstraint(
            f"mls_code IS NULL OR mls_code IN {MLS_CODES}", name=op.f(f"ck_{t}_mls_code_kind")
        ),
        sa.CheckConstraint(
            f"reason_code IS NULL OR reason_code IN {REASON_CODES}",
            name=op.f(f"ck_{t}_reason_code_kind"),
        ),
        sa.CheckConstraint(
            "reason_text IS NULL OR length(reason_text) BETWEEN 1 AND 500",
            name=op.f(f"ck_{t}_reason_text_length"),
        ),
        sa.CheckConstraint(f"xml_sha256 ~ {SHA256_HEX}", name=op.f(f"ck_{t}_xml_sha256_format")),
        sa.CheckConstraint(
            "(status = 'submitted') = (mls_code IS NULL)"
            " AND (status <> 'received' OR mls_code = 'AB')"
            " AND (status <> 'accepted' OR mls_code = 'AP')"
            " AND (status <> 'rejected' OR mls_code = 'RE')",
            name=op.f(f"ck_{t}_status_follows_code"),
        ),
        sa.CheckConstraint(
            "status = 'rejected' OR (reason_code IS NULL AND reason_text IS NULL)",
            name=op.f(f"ck_{t}_reason_only_when_rejected"),
        ),
        sa.CheckConstraint(
            "(decided_at IS NOT NULL) = (status IN ('accepted', 'rejected'))",
            name=op.f(f"ck_{t}_decided_iff_final"),
        ),
        sa.CheckConstraint(
            "task_id IS NULL OR status = 'rejected'", name=op.f(f"ck_{t}_task_only_when_rejected")
        ),
        _fk(t, "invoice_id", "invoices"),
        _fk(t, "connection_id", "connections"),
        _fk(t, "task_id", "ar_tasks"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_id",
            "document_id",
            name=op.f(f"uq_{t}_tenant_id_connection_id_document_id"),
        ),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_invoice_id"), t, ["tenant_id", "invoice_id"])
    op.create_index(op.f(f"ix_{t}_tenant_id_task_id"), t, ["tenant_id", "task_id"])

    # ---------------------------------------------------------------- status events
    t = "einvoice_status_events"
    op.create_table(
        t,
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("submission_id", sa.UUID(), nullable=False),
        sa.Column("webhook_id", sa.Text(), nullable=False),
        sa.Column("mls_id", sa.Text(), nullable=False),
        sa.Column("mls_code", sa.Text(), nullable=False),
        sa.Column("reason_code", sa.Text(), nullable=True),
        sa.Column("reason_text", sa.Text(), nullable=True),
        sa.Column("issued_on", sa.Date(), nullable=True),
        sa.Column("verdict", sa.Text(), nullable=False),
        _now("received_at"),
        sa.CheckConstraint(f"mls_code IN {MLS_CODES}", name=op.f(f"ck_{t}_mls_code_kind")),
        sa.CheckConstraint(
            f"reason_code IS NULL OR reason_code IN {REASON_CODES}",
            name=op.f(f"ck_{t}_reason_code_kind"),
        ),
        sa.CheckConstraint(
            "reason_text IS NULL OR length(reason_text) BETWEEN 1 AND 500",
            name=op.f(f"ck_{t}_reason_text_length"),
        ),
        sa.CheckConstraint(f"verdict IN {VERDICTS}", name=op.f(f"ck_{t}_verdict_kind")),
        sa.CheckConstraint(
            "length(webhook_id) BETWEEN 1 AND 200", name=op.f(f"ck_{t}_webhook_id_length")
        ),
        sa.CheckConstraint("length(mls_id) BETWEEN 1 AND 200", name=op.f(f"ck_{t}_mls_id_length")),
        _fk(t, "submission_id", "einvoice_submissions"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_submission_id"), t, ["tenant_id", "submission_id"])

    # ---------------------------------------------------------------- webhook receipts
    t = "einvoice_webhook_receipts"
    op.create_table(
        t,
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("webhook_id", sa.Text(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("body_sha256", sa.Text(), nullable=False),
        _now("received_at"),
        sa.Column("replays", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _now("last_replay_at", nullable=True),
        sa.CheckConstraint(
            "length(webhook_id) BETWEEN 1 AND 200", name=op.f(f"ck_{t}_webhook_id_length")
        ),
        sa.CheckConstraint(f"body_sha256 ~ {SHA256_HEX}", name=op.f(f"ck_{t}_body_sha256_format")),
        sa.CheckConstraint("replays >= 0", name=op.f(f"ck_{t}_replays_non_negative")),
        _fk(t, "connection_id", "connections"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("tenant_id", "webhook_id", name=op.f(f"pk_{t}")),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_connection_id"), t, ["tenant_id", "connection_id"])

    for table in NEW_TABLES:
        _rls(table)

    # ---------------------------------------------------------------- the pause reason
    op.drop_constraint(op.f(PAUSE_CHECK), "collection_cases", type_="check")
    op.create_check_constraint(op.f(PAUSE_CHECK), "collection_cases", _pause_check(PAUSES_AFTER))

    # ---------------------------------------------------------------- the pre-tenant lookup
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
    # A case paused for a rejected e-invoice can't survive the old CHECK: it goes back to
    # active (its workflow re-evaluates). FORCE RLS would hide every row (BUILD_LOG #014).
    op.execute("ALTER TABLE collection_cases NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE collection_cases SET status = 'active', paused_reason = NULL"
        " WHERE paused_reason = 'einvoice_rejected'"
    )
    op.execute("ALTER TABLE collection_cases FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(PAUSE_CHECK), "collection_cases", type_="check")
    op.create_check_constraint(op.f(PAUSE_CHECK), "collection_cases", _pause_check(PAUSES_BEFORE))
    for table in reversed(NEW_TABLES):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
