"""The dispute agent's tables (3.6): new columns on `disputes`, and `dispute_evidence`.

- **`disputes`** gains what the triage workflow writes: `delivered_on` (the delivery date
  from our own delivery record, when known; NULL = unknown, and the agent asks for the
  signed delivery note instead of guessing a claim window), `recommendation` (the checked
  `DisputeRecommendation` and the code's verdict on it, jsonb), `recommended_amount`,
  `workflow_id`. `claimed_amount` becomes **nullable**: a customer who writes "some boxes
  were damaged" names no amount, and the row must not invent one (CHECK: NULL or > 0).
  `(tenant_id, source_email_id)` becomes **UNIQUE** (it replaces the plain index): one
  dispute per source email, the idempotency key of `open_dispute` (NULLs stay distinct, so
  the 25 past disputes without an email are fine). A `recommended` dispute must carry its
  recommendation (CHECK).
- **`dispute_evidence`** (BLUEPRINT 5.5): one row per tool result the agent was shown.
  `run_id` + `handle` (`E1`, `E2` ...) name it inside one agent run: the model cites the
  handle, never a UUID, so a recording replays whatever ids the database hands out.
  `kind` (`clause` / `similar_case` / `invoice_fact` / `einvoice_status` /
  `group_exposure`), `ref_id` (the section, past dispute, invoice or customer it came from;
  no FK, several kinds), `ref` (its human name: `MSA §7.3`, `D-001`, `INV-2026-0076`),
  `excerpt` (≤ 2,000 chars, from the TRUSTED source only: contract text or structured
  fields, never email text), `score`. Written once, never updated; composite FK to the
  dispute (NO ACTION: evidence outlives nothing); forced RLS.

Revision ID: 0016
Revises: 0015
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
EVIDENCE_KINDS = ("clause", "similar_case", "invoice_fact", "einvoice_status", "group_exposure")


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def upgrade() -> None:
    op.add_column("disputes", sa.Column("delivered_on", sa.Date(), nullable=True))
    op.add_column(
        "disputes",
        sa.Column("recommendation", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("disputes", sa.Column("recommended_amount", sa.Numeric(18, 2), nullable=True))
    op.add_column("disputes", sa.Column("workflow_id", sa.Text(), nullable=True))
    op.alter_column("disputes", "claimed_amount", existing_type=sa.Numeric(18, 2), nullable=True)
    op.drop_constraint(op.f("ck_disputes_claimed_amount_positive"), "disputes", type_="check")
    op.create_check_constraint(
        op.f("ck_disputes_claimed_amount_positive"),
        "disputes",
        "claimed_amount IS NULL OR claimed_amount > 0",
    )
    op.create_check_constraint(
        op.f("ck_disputes_delivered_before_opened"),
        "disputes",
        "delivered_on IS NULL OR delivered_on <= opened_on",
    )
    op.create_check_constraint(
        op.f("ck_disputes_recommendation_is_an_object"),
        "disputes",
        "recommendation IS NULL OR jsonb_typeof(recommendation) = 'object'",
    )
    op.create_check_constraint(
        op.f("ck_disputes_recommended_amount_positive"),
        "disputes",
        "recommended_amount IS NULL OR recommended_amount > 0",
    )
    op.create_check_constraint(
        op.f("ck_disputes_recommended_has_recommendation"),
        "disputes",
        "status <> 'recommended' OR recommendation IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_disputes_workflow_id_length"),
        "disputes",
        "workflow_id IS NULL OR length(workflow_id) BETWEEN 1 AND 300",
    )
    op.drop_index(op.f("ix_disputes_tenant_id_source_email_id"), table_name="disputes")
    op.create_unique_constraint(
        op.f("uq_disputes_tenant_id_source_email_id"), "disputes", ["tenant_id", "source_email_id"]
    )

    op.create_table(
        "dispute_evidence",
        sa.Column("dispute_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("handle", sa.Text(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                *EVIDENCE_KINDS,
                name="evidence_kind",
                native_enum=False,
                create_constraint=True,
                length=max(len(v) for v in EVIDENCE_KINDS),
            ),
            nullable=False,
        ),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("ref_id", sa.UUID(), nullable=True),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=False),
        sa.Column("score", sa.Numeric(8, 6), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "handle ~ '^E[1-9][0-9]{0,2}$'", name=op.f("ck_dispute_evidence_handle_format")
        ),
        sa.CheckConstraint(
            "length(tool) BETWEEN 1 AND 50", name=op.f("ck_dispute_evidence_tool_length")
        ),
        sa.CheckConstraint(
            "length(ref) BETWEEN 1 AND 200", name=op.f("ck_dispute_evidence_ref_length")
        ),
        sa.CheckConstraint(
            "length(excerpt) <= 2000", name=op.f("ck_dispute_evidence_excerpt_length")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_dispute_evidence_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "dispute_id"],
            ["disputes.tenant_id", "disputes.id"],
            name=op.f("fk_dispute_evidence_tenant_id_dispute_id"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dispute_evidence")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_dispute_evidence_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "dispute_id",
            "run_id",
            "handle",
            name=op.f("uq_dispute_evidence_tenant_id_dispute_id_run_id_handle"),
        ),
    )
    _rls("dispute_evidence")


def downgrade() -> None:
    op.execute("DROP POLICY tenant_isolation ON dispute_evidence")
    op.drop_table("dispute_evidence")
    op.drop_constraint(op.f("uq_disputes_tenant_id_source_email_id"), "disputes", type_="unique")
    op.create_index(
        op.f("ix_disputes_tenant_id_source_email_id"), "disputes", ["tenant_id", "source_email_id"]
    )
    for name in (
        "workflow_id_length",
        "recommended_has_recommendation",
        "recommended_amount_positive",
        "recommendation_is_an_object",
        "delivered_before_opened",
        "claimed_amount_positive",
    ):
        op.drop_constraint(op.f(f"ck_disputes_{name}"), "disputes", type_="check")
    # Disputes opened without an amount can't stay under the old NOT NULL: they are new
    # triage rows (3.6) and go with the feature. FORCE is off for this transaction only.
    op.execute("ALTER TABLE disputes NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM disputes WHERE claimed_amount IS NULL")
    op.execute("ALTER TABLE disputes FORCE ROW LEVEL SECURITY")
    op.alter_column("disputes", "claimed_amount", existing_type=sa.Numeric(18, 2), nullable=False)
    op.create_check_constraint(
        op.f("ck_disputes_claimed_amount_positive"), "disputes", "claimed_amount > 0"
    )
    for column in ("workflow_id", "recommended_amount", "recommendation", "delivered_on"):
        op.drop_column("disputes", column)
