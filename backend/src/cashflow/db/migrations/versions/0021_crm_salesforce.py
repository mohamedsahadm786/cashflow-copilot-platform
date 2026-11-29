"""The CRM connector (4.0, ADR-021): relationships, CRM contacts and deals, sales holds.

- **`customers.code`**: the ERP's own reference for a customer (Odoo `ref`, the corpus
  `code`), synced from now on. The CRM links an account to a customer by it (Salesforce
  External ID `Cashflow_Customer_Code__c`). Indexed, not unique: a code that matches two
  customers links neither.
- **`tenants.sales_hold_min_amount`** (AED, default 100,000.00, > 0 and ≤ 100,000,000) and
  **`tenants.sales_hold_window_days`** (default 90, 1-365): the settings tab's two fields.
- **`customer_relationships`**: one linked CRM account per customer (owner, rating, type).
- **`crm_contacts`**: the accounts' people, **information only**: never on the allowlist
  (`contacts` stays the allowlist; nothing here is read by the sender gate or the send).
- **`crm_opportunities`**: the accounts' deals (`customer_id` NULL once unlinked,
  `deleted_at` once the CRM deleted it).
- **`sales_holds`**: `active` / `released`, why and by whom; a partial unique index keeps one
  active hold per customer and deal (the idempotency guard of the hold rule).

Every new table: forced RLS with the same `tenant_isolation` policy as the others.

Revision ID: 0021
Revises: 0020
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
HOLD_STATUSES = ("active", "released")
RELEASE_REASONS = (
    "by_person",
    "deal_closed",
    "out_of_window",
    "deal_deleted",
    "below_amount",
    "not_aed",
    "unlinked",
    "crm_disconnected",
)
NEW_TABLES = ("sales_holds", "crm_opportunities", "crm_contacts", "customer_relationships")


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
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


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id"), ondelete="RESTRICT"
    )


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{target}.tenant_id", f"{target}.id"],
        name=op.f(f"fk_{table}_tenant_id_{column}"),
        ondelete=ondelete,
    )


def upgrade() -> None:
    # ---------------------------------------------------------------- customers.code
    op.add_column("customers", sa.Column("code", sa.Text(), nullable=True))
    op.create_index(op.f("ix_customers_tenant_id_code"), "customers", ["tenant_id", "code"])
    op.create_check_constraint(
        op.f("ck_customers_code_length"),
        "customers",
        "code IS NULL OR length(code) BETWEEN 1 AND 64",
    )

    # ---------------------------------------------------------------- the two settings
    op.add_column(
        "tenants",
        sa.Column(
            "sales_hold_min_amount",
            sa.Numeric(18, 2),
            server_default=sa.text("100000.00"),
            nullable=False,
        ),
    )
    op.add_column(
        "tenants",
        sa.Column(
            "sales_hold_window_days", sa.Integer(), server_default=sa.text("90"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_tenants_sales_hold_min_amount_range"),
        "tenants",
        "sales_hold_min_amount > 0 AND sales_hold_min_amount <= 100000000",
    )
    op.create_check_constraint(
        op.f("ck_tenants_sales_hold_window_days_range"),
        "tenants",
        "sales_hold_window_days BETWEEN 1 AND 365",
    )

    # ---------------------------------------------------------------- customer_relationships
    t = "customer_relationships"
    op.create_table(
        t,
        sa.Column("customer_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("crm_account_id", sa.Text(), nullable=False),
        sa.Column("account_name", sa.Text(), nullable=False),
        sa.Column("owner_name", sa.Text(), nullable=True),
        sa.Column("owner_email", sa.Text(), nullable=True),
        sa.Column("rating", sa.Text(), nullable=True),
        sa.Column("account_type", sa.Text(), nullable=True),
        sa.Column("crm_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "synced_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        *_common(),
        sa.CheckConstraint(
            "owner_email IS NULL OR owner_email = lower(owner_email)",
            name=op.f(f"ck_{t}_owner_email_lower"),
        ),
        _fk(t, "customer_id", "customers", "RESTRICT"),
        _fk(t, "connection_id", "connections", "CASCADE"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint("tenant_id", "customer_id", name=op.f(f"uq_{t}_tenant_id_customer_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_id",
            "crm_account_id",
            name=op.f(f"uq_{t}_tenant_id_connection_id_crm_account_id"),
        ),
    )

    # ---------------------------------------------------------------- crm_contacts
    t = "crm_contacts"
    op.create_table(
        t,
        sa.Column("customer_id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("crm_contact_id", sa.Text(), nullable=False),
        sa.Column("crm_account_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("crm_updated_at", sa.DateTime(timezone=True), nullable=False),
        *_common(),
        sa.CheckConstraint(
            "email IS NULL OR email = lower(email)", name=op.f(f"ck_{t}_email_lower")
        ),
        _fk(t, "customer_id", "customers", "RESTRICT"),
        _fk(t, "connection_id", "connections", "CASCADE"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_id",
            "crm_contact_id",
            name=op.f(f"uq_{t}_tenant_id_connection_id_crm_contact_id"),
        ),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_customer_id"), t, ["tenant_id", "customer_id"])

    # ---------------------------------------------------------------- crm_opportunities
    t = "crm_opportunities"
    op.create_table(
        t,
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("customer_id", sa.UUID(), nullable=True),
        sa.Column("crm_opportunity_id", sa.Text(), nullable=False),
        sa.Column("crm_account_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("stage_name", sa.Text(), nullable=False),
        sa.Column("close_date", sa.Date(), nullable=True),
        sa.Column("is_closed", sa.Boolean(), nullable=False),
        sa.Column("is_won", sa.Boolean(), nullable=False),
        sa.Column("crm_updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *_common(),
        sa.CheckConstraint(
            "currency IS NULL OR currency ~ '^[A-Z]{3}$'", name=op.f(f"ck_{t}_currency_format")
        ),
        sa.CheckConstraint(
            "amount IS NULL OR amount >= 0", name=op.f(f"ck_{t}_amount_not_negative")
        ),
        sa.CheckConstraint("is_won = false OR is_closed", name=op.f(f"ck_{t}_won_means_closed")),
        _fk(t, "customer_id", "customers", "RESTRICT"),
        _fk(t, "connection_id", "connections", "CASCADE"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "connection_id",
            "crm_opportunity_id",
            name=op.f(f"uq_{t}_tenant_id_connection_id_crm_opportunity_id"),
        ),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_customer_id"), t, ["tenant_id", "customer_id"])

    # ---------------------------------------------------------------- sales_holds
    t = "sales_holds"
    op.create_table(
        t,
        sa.Column("customer_id", sa.UUID(), nullable=False),
        sa.Column("opportunity_id", sa.UUID(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                *HOLD_STATUSES,
                name="status",
                native_enum=False,
                create_constraint=True,
                length=max(len(v) for v in HOLD_STATUSES),
            ),
            server_default="active",
            nullable=False,
        ),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("close_date", sa.Date(), nullable=False),
        sa.Column("opportunity_name", sa.Text(), nullable=False),
        sa.Column("owner_name", sa.Text(), nullable=True),
        sa.Column(
            "opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "release_reason",
            sa.Enum(
                *RELEASE_REASONS,
                name="release_reason",
                native_enum=False,
                create_constraint=True,
                length=max(len(v) for v in RELEASE_REASONS),
            ),
            nullable=True,
        ),
        sa.Column("released_by", sa.UUID(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        *_common(),
        sa.CheckConstraint(
            "(status = 'released') = (released_at IS NOT NULL)"
            " AND (status = 'released') = (release_reason IS NOT NULL)",
            name=op.f(f"ck_{t}_released_has_when_and_why"),
        ),
        sa.CheckConstraint(
            "release_reason IS DISTINCT FROM 'by_person'"
            " OR (released_by IS NOT NULL AND comment IS NOT NULL)",
            name=op.f(f"ck_{t}_person_release_has_who_and_comment"),
        ),
        sa.CheckConstraint(
            "comment IS NULL OR length(comment) BETWEEN 1 AND 500",
            name=op.f(f"ck_{t}_comment_length"),
        ),
        sa.CheckConstraint("amount > 0", name=op.f(f"ck_{t}_amount_positive")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f(f"ck_{t}_currency_format")),
        _fk(t, "customer_id", "customers", "RESTRICT"),
        _fk(t, "opportunity_id", "crm_opportunities", "RESTRICT"),
        _fk(t, "released_by", "users", "RESTRICT"),
        _tenant_fk(t),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{t}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{t}_tenant_id_id")),
    )
    op.create_index(
        "uq_sales_holds_one_active",
        t,
        ["tenant_id", "customer_id", "opportunity_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(op.f(f"ix_{t}_tenant_id_customer_id"), t, ["tenant_id", "customer_id"])
    op.create_index(op.f(f"ix_{t}_tenant_id_opportunity_id"), t, ["tenant_id", "opportunity_id"])
    op.create_index(op.f(f"ix_{t}_tenant_id_released_by"), t, ["tenant_id", "released_by"])

    for table in NEW_TABLES:
        _rls(table)


def downgrade() -> None:
    for table in NEW_TABLES:  # children first
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.drop_table(table)
    op.drop_constraint(op.f("ck_tenants_sales_hold_window_days_range"), "tenants", type_="check")
    op.drop_constraint(op.f("ck_tenants_sales_hold_min_amount_range"), "tenants", type_="check")
    op.drop_column("tenants", "sales_hold_window_days")
    op.drop_column("tenants", "sales_hold_min_amount")
    op.drop_constraint(op.f("ck_customers_code_length"), "customers", type_="check")
    op.drop_index(op.f("ix_customers_tenant_id_code"), table_name="customers")
    op.drop_column("customers", "code")
