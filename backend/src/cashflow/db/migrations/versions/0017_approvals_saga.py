"""Dispute approvals and the credit-note saga (3.7): `credit_notes`, `outbound_messages`,
the decision columns on `disputes`, and the per-contact email cap on `tenants`.

- **`disputes`** gains `decision_id` (what this round's approvals point at: a new round gets
  a new id, so the same people may decide again after the ERP refused a credit note before
  creating it), `decided_action` / `decided_amount` (what the person approved: the
  recommendation as is, or as they modified it; written at step 1 so step 2 approves
  exactly that), and the status `awaiting_evidence` (an accepted `request_evidence`).
- **`credit_notes`** (BLUEPRINT 5.5): `requested` in the approval's transaction, then the
  saga's ERP id and number; `erp_ref` = the dispute's number (the ERP-side idempotency
  key); one live credit note per dispute (partial unique index, `cancelled` excluded).
- **`outbound_messages`** (BLUEPRINT 5.5): the drafted reply; nothing is sent from `draft`;
  one per dispute per template; the caps index `(tenant, to_email, send_started_at)`.
- **`tenants`**: `daily_email_cap` default 200 → **500** (the approved value, 27 Nov 2026;
  rows still at the old default move with it: nobody chose 200) and the new
  `daily_contact_email_cap` (default **3**).

Revision ID: 0017
Revises: 0016
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
STATUS_CHECK = "ck_disputes_dispute_status"
STATUSES_BEFORE = (
    "open",
    "investigating",
    "recommended",
    "awaiting_controller",
    "approved",
    "rejected",
    "resolved",
    "closed_no_action",
    "needs_manual_action",
)
STATUSES_AFTER = (*STATUSES_BEFORE, "awaiting_evidence")
DECIDED = ("reject_claim", "full_credit", "partial_credit", "request_evidence")
CREDIT_STATUSES = (
    "requested",
    "created_in_erp",
    "e_invoice_submitted",
    "accepted",
    "rejected",
    "cancelled",
)
OUTBOUND_STATUSES = ("draft", "approved", "sending", "sent", "blocked", "failed", "discarded")
LANGUAGES = ("en", "ar", "bilingual")


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(v) for v in values),
    )


def _check(values: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def _base_columns() -> list[sa.Column[object]]:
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


def _fk(table: str, cols: list[str], target: str) -> sa.ForeignKeyConstraint:
    name = f"fk_{table}_" + "_".join(cols)
    return sa.ForeignKeyConstraint(cols, [f"{target}.tenant_id", f"{target}.id"], name=op.f(name))


def upgrade() -> None:
    # ------------------------------------------------------------------ tenants
    op.alter_column("tenants", "daily_email_cap", server_default=sa.text("500"))
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE tenants SET daily_email_cap = 500 WHERE daily_email_cap = 200")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.add_column(
        "tenants",
        sa.Column(
            "daily_contact_email_cap", sa.Integer(), server_default=sa.text("3"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_tenants_contact_email_cap_not_negative"),
        "tenants",
        "daily_contact_email_cap >= 0",
    )

    # ------------------------------------------------------------------ disputes
    op.drop_constraint(op.f(STATUS_CHECK), "disputes", type_="check")
    op.create_check_constraint(op.f(STATUS_CHECK), "disputes", _check(STATUSES_AFTER))
    op.add_column(
        "disputes",
        sa.Column("decision_id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
    )
    op.add_column(
        "disputes", sa.Column("decided_action", _enum("decided_action", *DECIDED), nullable=True)
    )
    op.add_column("disputes", sa.Column("decided_amount", sa.Numeric(18, 2), nullable=True))
    op.create_unique_constraint(
        op.f("uq_disputes_tenant_id_decision_id"), "disputes", ["tenant_id", "decision_id"]
    )
    op.create_check_constraint(
        op.f("ck_disputes_decided_amount_positive"),
        "disputes",
        "decided_amount IS NULL OR decided_amount > 0",
    )
    op.create_check_constraint(
        op.f("ck_disputes_decided_amount_only_for_credit"),
        "disputes",
        "decided_amount IS NULL OR decided_action IN ('full_credit', 'partial_credit')",
    )

    # ------------------------------------------------------------------ credit_notes
    op.create_table(
        "credit_notes",
        sa.Column("invoice_id", sa.UUID(), nullable=False),
        sa.Column("dispute_id", sa.UUID(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status",
            _enum("credit_note_status", *CREDIT_STATUSES),
            server_default="requested",
            nullable=False,
        ),
        sa.Column("erp_id", sa.Text(), nullable=True),
        sa.Column("erp_ref", sa.Text(), nullable=False),
        sa.Column("number", sa.Text(), nullable=True),
        sa.Column("mls_code", sa.Text(), nullable=True),
        *_base_columns(),
        sa.CheckConstraint("amount > 0", name=op.f("ck_credit_notes_amount_positive")),
        sa.CheckConstraint(
            "length(reason) BETWEEN 1 AND 500", name=op.f("ck_credit_notes_reason_length")
        ),
        sa.CheckConstraint(
            "length(erp_ref) BETWEEN 1 AND 50", name=op.f("ck_credit_notes_erp_ref_length")
        ),
        sa.CheckConstraint(
            "(erp_id IS NOT NULL) = (status NOT IN ('requested', 'cancelled'))",
            name=op.f("ck_credit_notes_erp_id_iff_created"),
        ),
        sa.CheckConstraint(
            "mls_code IS NULL OR mls_code IN ('AB', 'AP', 'RE')",
            name=op.f("ck_credit_notes_mls_code"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_credit_notes_tenant_id"),
            ondelete="RESTRICT",
        ),
        _fk("credit_notes", ["tenant_id", "invoice_id"], "invoices"),
        _fk("credit_notes", ["tenant_id", "dispute_id"], "disputes"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credit_notes")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_credit_notes_tenant_id_id")),
    )
    for cols in (["tenant_id", "invoice_id"], ["tenant_id", "dispute_id"], ["tenant_id", "status"]):
        op.create_index(op.f("ix_credit_notes_" + "_".join(cols)), "credit_notes", cols)
    op.create_index(
        "uq_credit_notes_live_per_dispute",
        "credit_notes",
        ["tenant_id", "dispute_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'cancelled'"),
    )
    _rls("credit_notes")

    # ------------------------------------------------------------------ outbound_messages
    op.create_table(
        "outbound_messages",
        sa.Column("dispute_id", sa.UUID(), nullable=False),
        sa.Column("credit_note_id", sa.UUID(), nullable=True),
        sa.Column("to_contact_id", sa.UUID(), nullable=False),
        sa.Column("to_email", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("language", _enum("reply_language", *LANGUAGES), nullable=False),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column(
            "status",
            _enum("outbound_status", *OUTBOUND_STATUSES),
            server_default="draft",
            nullable=False,
        ),
        sa.Column("approved_by", sa.UUID(), nullable=True),
        sa.Column("edited_by", sa.UUID(), nullable=True),
        sa.Column("send_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_message_id", sa.Text(), nullable=True),
        sa.Column("blocked_reason", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        *_base_columns(),
        sa.CheckConstraint(
            "to_email = lower(to_email) AND to_email LIKE '%_@_%'",
            name=op.f("ck_outbound_messages_to_email"),
        ),
        sa.CheckConstraint(
            "length(subject) BETWEEN 1 AND 300", name=op.f("ck_outbound_messages_subject_length")
        ),
        sa.CheckConstraint(
            "length(body) BETWEEN 1 AND 20000", name=op.f("ck_outbound_messages_body_length")
        ),
        sa.CheckConstraint(
            "length(template) BETWEEN 1 AND 100", name=op.f("ck_outbound_messages_template_length")
        ),
        sa.CheckConstraint(
            "status NOT IN ('approved', 'sending', 'sent') OR approved_by IS NOT NULL",
            name=op.f("ck_outbound_messages_approved_has_approver"),
        ),
        sa.CheckConstraint(
            "status <> 'sent' OR (sent_at IS NOT NULL AND provider_message_id IS NOT NULL)",
            name=op.f("ck_outbound_messages_sent_has_proof"),
        ),
        sa.CheckConstraint(
            "(status = 'blocked') = (blocked_reason IS NOT NULL)",
            name=op.f("ck_outbound_messages_blocked_iff_reason"),
        ),
        sa.CheckConstraint(
            "status NOT IN ('sending', 'sent') OR send_started_at IS NOT NULL",
            name=op.f("ck_outbound_messages_sending_has_start"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_outbound_messages_tenant_id"),
            ondelete="RESTRICT",
        ),
        _fk("outbound_messages", ["tenant_id", "dispute_id"], "disputes"),
        _fk("outbound_messages", ["tenant_id", "credit_note_id"], "credit_notes"),
        _fk("outbound_messages", ["tenant_id", "to_contact_id"], "contacts"),
        _fk("outbound_messages", ["tenant_id", "approved_by"], "users"),
        _fk("outbound_messages", ["tenant_id", "edited_by"], "users"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbound_messages")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_outbound_messages_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "dispute_id",
            "template",
            name=op.f("uq_outbound_messages_tenant_id_dispute_id_template"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "provider_message_id",
            name=op.f("uq_outbound_messages_tenant_id_provider_message_id"),
        ),
    )
    for cols in (
        ["tenant_id", "credit_note_id"],
        ["tenant_id", "to_contact_id"],
        ["tenant_id", "approved_by"],
        ["tenant_id", "edited_by"],
        ["tenant_id", "status"],
        ["tenant_id", "to_email", "send_started_at"],
    ):
        op.create_index(op.f("ix_outbound_messages_" + "_".join(cols)), "outbound_messages", cols)
    _rls("outbound_messages")


def downgrade() -> None:
    op.execute("DROP POLICY tenant_isolation ON outbound_messages")
    op.drop_table("outbound_messages")
    op.execute("DROP POLICY tenant_isolation ON credit_notes")
    op.drop_table("credit_notes")
    for name in ("decided_amount_only_for_credit", "decided_amount_positive"):
        op.drop_constraint(op.f(f"ck_disputes_{name}"), "disputes", type_="check")
    op.drop_constraint(op.f("uq_disputes_tenant_id_decision_id"), "disputes", type_="unique")
    for column in ("decided_amount", "decided_action", "decision_id"):
        op.drop_column("disputes", column)
    # A dispute waiting for evidence goes back to `recommended` (it still holds its
    # recommendation). FORCE is off for this transaction only (as in 0012).
    op.execute("ALTER TABLE disputes NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE disputes SET status = 'recommended' WHERE status = 'awaiting_evidence'")
    op.execute("ALTER TABLE disputes FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(STATUS_CHECK), "disputes", type_="check")
    op.create_check_constraint(op.f(STATUS_CHECK), "disputes", _check(STATUSES_BEFORE))
    op.drop_constraint(op.f("ck_tenants_contact_email_cap_not_negative"), "tenants", type_="check")
    op.drop_column("tenants", "daily_contact_email_cap")
    op.alter_column("tenants", "daily_email_cap", server_default=sa.text("200"))
