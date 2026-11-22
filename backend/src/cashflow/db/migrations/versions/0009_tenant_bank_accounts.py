"""tenant_bank_accounts: the bank accounts a tenant owns (phase 2.4c, agreed 21 Nov 2026).

A bank file is loaded only if its statement account is registered here for the tenant; a file
for any other account is refused (no lines), audited, and becomes a task for a person. A tenant
table like every other: forced RLS with the `tenant_isolation` policy (migration 0002).

Revision ID: 0009
Revises: 0008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "tenant_bank_accounts",
        sa.Column("iban", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "iban ~ '^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$'",
            name=op.f("ck_tenant_bank_accounts_iban_format"),
        ),
        sa.CheckConstraint(
            "label IS NULL OR length(label) BETWEEN 1 AND 100",
            name=op.f("ck_tenant_bank_accounts_label_length"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_tenant_bank_accounts_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenant_bank_accounts")),
        sa.UniqueConstraint(
            "tenant_id", "iban", name=op.f("uq_tenant_bank_accounts_tenant_id_iban")
        ),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_tenant_bank_accounts_tenant_id_id")),
    )
    # Same isolation as every tenant table (0002): forced, fails closed without a tenant.
    op.execute("ALTER TABLE tenant_bank_accounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant_bank_accounts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenant_bank_accounts"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY tenant_isolation ON tenant_bank_accounts")
    op.drop_table("tenant_bank_accounts")
