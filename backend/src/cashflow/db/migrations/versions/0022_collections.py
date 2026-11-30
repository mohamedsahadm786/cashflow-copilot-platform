"""Collections (4.1): collection cases, reminder drafts, the dunning cadence settings.

- **`tenants.dunning_*`**: the cadence in days after the due date (friendly 1, firm 15,
  final notice 30, stop and call 45; each 1-120, strictly increasing: one CHECK) and the
  pre-due reminder switch (default off).
- **`collection_cases`**: one per invoice, ever; status, last handled step, pause reason,
  next action date, outcome, the promise to pay, who stopped it.
- **`collection_drafts`**: one live reminder draft per case step (model or template, the
  failed checks, the fallback reason), linked to its `outbound_messages` row.
- **`outbound_messages`**: `dispute_id` becomes nullable; `collection_case_id` added;
  exactly one of the two (CHECK `one_owner`); `required_role` (`controller` for a final
  notice).

Every new table: forced RLS with the same `tenant_isolation` policy as the others.

Revision ID: 0022
Revises: 0021
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
CASE_STATUSES = ("active", "paused", "waiting_approval", "closed", "stopped")
PAUSES = ("dispute", "sales_hold", "promise_to_pay", "no_allowlisted_contact")
OUTCOMES = ("paid", "credited", "cancelled", "call_customer", "stopped_by_person")
DRAFT_STATUSES = ("pending", "approved", "sent", "rejected", "blocked", "withdrawn", "failed")
LANGUAGES = ("en", "ar", "bilingual")
NEW_TABLES = ("collection_cases", "collection_drafts")
CADENCE = {"friendly": 1, "firm": 15, "final": 30, "stop": 45}


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def _enum(values: tuple[str, ...], name: str) -> sa.Enum:
    return sa.Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(v) for v in values),
    )


def _common() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _fk(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{target}.tenant_id", f"{target}.id"],
        name=op.f(f"fk_{table}_tenant_id_{column}"),
    )


def upgrade() -> None:
    # ---------------------------------------------------------------- the cadence settings
    for name, day in CADENCE.items():
        op.add_column(
            "tenants",
            sa.Column(
                f"dunning_{name}_day",
                sa.Integer(),
                server_default=sa.text(str(day)),
                nullable=False,
            ),
        )
    op.add_column(
        "tenants",
        sa.Column("dunning_pre_due", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_tenants_dunning_cadence"),
        "tenants",
        "dunning_friendly_day BETWEEN 1 AND 120 AND dunning_firm_day BETWEEN 1 AND 120"
        " AND dunning_final_day BETWEEN 1 AND 120 AND dunning_stop_day BETWEEN 1 AND 120"
        " AND dunning_friendly_day < dunning_firm_day"
        " AND dunning_firm_day < dunning_final_day"
        " AND dunning_final_day < dunning_stop_day",
    )

    # ---------------------------------------------------------------- collection_cases
    t = "collection_cases"
    op.create_table(
        t,
        sa.Column("invoice_id", sa.UUID(), nullable=False),
        sa.Column("customer_id", sa.UUID(), nullable=False),
        sa.Column(
            "status",
            _enum(CASE_STATUSES, "collection_status"),
            server_default="active",
            nullable=False,
        ),
        sa.Column("step", sa.SmallInteger(), nullable=True),
        sa.Column("paused_reason", _enum(PAUSES, "paused_reason"), nullable=True),
        sa.Column("next_action_on", sa.Date(), nullable=True),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", _enum(OUTCOMES, "collection_outcome"), nullable=True),
        sa.Column("workflow_id", sa.Text(), nullable=False),
        sa.Column("promised_until", sa.Date(), nullable=True),
        sa.Column("promise_email_id", sa.UUID(), nullable=True),
        sa.Column("stopped_by", sa.UUID(), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        *_common(),
        sa.CheckConstraint("step IS NULL OR step BETWEEN 0 AND 4", name=op.f(f"ck_{t}_step_range")),
        sa.CheckConstraint(
            "(status = 'paused') = (paused_reason IS NOT NULL)",
            name=op.f(f"ck_{t}_paused_iff_reason"),
        ),
        sa.CheckConstraint(
            "(status IN ('closed', 'stopped')) = (outcome IS NOT NULL)",
            name=op.f(f"ck_{t}_ended_iff_outcome"),
        ),
        sa.CheckConstraint(
            "outcome IS DISTINCT FROM 'stopped_by_person' OR stopped_by IS NOT NULL",
            name=op.f(f"ck_{t}_person_stop_has_who"),
        ),
        sa.CheckConstraint(
            "(promised_until IS NULL) = (promise_email_id IS NULL)",
            name=op.f(f"ck_{t}_promise_has_email"),
        ),
        sa.CheckConstraint(
            "length(workflow_id) BETWEEN 1 AND 200", name=op.f(f"ck_{t}_workflow_id_length")
        ),
        _fk(t, "invoice_id", "invoices"),
        _fk(t, "customer_id", "customers"),
        _fk(t, "promise_email_id", "email_messages"),
        _fk(t, "stopped_by", "users"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{t}_tenant_id"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint("tenant_id", "invoice_id", name=op.f(f"uq_{t}_tenant_id_invoice_id")),
    )
    for cols in (("customer_id",), ("status",), ("promise_email_id",), ("stopped_by",)):
        op.create_index(op.f(f"ix_{t}_tenant_id_{'_'.join(cols)}"), t, ["tenant_id", *cols])

    # ---------------------------------------------------------------- outbound_messages
    m = "outbound_messages"
    op.alter_column(m, "dispute_id", existing_type=sa.UUID(), nullable=True)
    op.add_column(m, sa.Column("collection_case_id", sa.UUID(), nullable=True))
    op.add_column(m, sa.Column("required_role", sa.Text(), nullable=True))
    op.create_foreign_key(
        op.f(f"fk_{m}_tenant_id_collection_case_id"),
        m,
        "collection_cases",
        ["tenant_id", "collection_case_id"],
        ["tenant_id", "id"],
    )
    op.create_index(
        op.f(f"ix_{m}_tenant_id_collection_case_id"), m, ["tenant_id", "collection_case_id"]
    )
    op.create_check_constraint(
        op.f(f"ck_{m}_one_owner"), m, "num_nonnulls(dispute_id, collection_case_id) = 1"
    )
    op.create_check_constraint(
        op.f(f"ck_{m}_required_role_kind"),
        m,
        "required_role IS NULL OR required_role = 'controller'",
    )

    # ---------------------------------------------------------------- collection_drafts
    t = "collection_drafts"
    op.create_table(
        t,
        sa.Column("case_id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("step", sa.SmallInteger(), nullable=False),
        sa.Column("tone", sa.Text(), nullable=False),
        sa.Column("language", _enum(LANGUAGES, "draft_language"), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("fallback_reason", sa.Text(), nullable=True),
        sa.Column(
            "checks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            _enum(DRAFT_STATUSES, "draft_status"),
            server_default="pending",
            nullable=False,
        ),
        *_common(),
        sa.CheckConstraint("step BETWEEN 0 AND 3", name=op.f(f"ck_{t}_step_range")),
        sa.CheckConstraint("source IN ('model', 'template')", name=op.f(f"ck_{t}_source_kind")),
        sa.CheckConstraint(
            "(source = 'template') = (fallback_reason IS NOT NULL)",
            name=op.f(f"ck_{t}_template_iff_reason"),
        ),
        sa.CheckConstraint("length(body) BETWEEN 1 AND 20000", name=op.f(f"ck_{t}_body_length")),
        sa.CheckConstraint("tone IN ('friendly', 'firm', 'final')", name=op.f(f"ck_{t}_tone_kind")),
        _fk(t, "case_id", "collection_cases"),
        _fk(t, "message_id", "outbound_messages"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{t}_tenant_id"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint("tenant_id", "message_id", name=op.f(f"uq_{t}_tenant_id_message_id")),
    )
    op.create_index(
        "uq_collection_drafts_live_step",
        t,
        ["tenant_id", "case_id", "step"],
        unique=True,
        postgresql_where=sa.text("status <> 'withdrawn'"),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_case_id"), t, ["tenant_id", "case_id"])

    for table in NEW_TABLES:
        _rls(table)


def downgrade() -> None:
    for table in reversed(NEW_TABLES):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
    op.drop_table("collection_drafts")
    m = "outbound_messages"
    # A reminder has no dispute: it can't survive `dispute_id NOT NULL`. FORCE RLS would hide
    # every row from the migration's owner (BUILD_LOG #014), so it is lifted for the delete.
    op.execute(f"ALTER TABLE {m} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"DELETE FROM {m} WHERE collection_case_id IS NOT NULL")
    op.execute(f"ALTER TABLE {m} FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(f"ck_{m}_required_role_kind"), m, type_="check")
    op.drop_constraint(op.f(f"ck_{m}_one_owner"), m, type_="check")
    op.drop_index(op.f(f"ix_{m}_tenant_id_collection_case_id"), table_name=m)
    op.drop_constraint(op.f(f"fk_{m}_tenant_id_collection_case_id"), m, type_="foreignkey")
    op.drop_column(m, "required_role")
    op.drop_column(m, "collection_case_id")
    op.alter_column(m, "dispute_id", existing_type=sa.UUID(), nullable=False)
    op.drop_table("collection_cases")
    op.drop_constraint(op.f("ck_tenants_dunning_cadence"), "tenants", type_="check")
    op.drop_column("tenants", "dunning_pre_due")
    for name in reversed(CADENCE):
        op.drop_column("tenants", f"dunning_{name}_day")
