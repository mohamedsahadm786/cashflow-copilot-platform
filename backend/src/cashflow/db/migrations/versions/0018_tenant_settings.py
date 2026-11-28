"""The tenant settings tab (3.7b, approved 28 Nov 2026): dual approval and the settings ranges.

- **`dual_approval_rules`** (new): per tenant and money action (`payment_allocation`,
  `credit_note`), an optional amount above which two different people must approve,
  whatever the first one's limit ("four eyes"). No row = off. Natural key
  `(tenant_id, action_type)` like `approval_limits`; forced RLS like every tenant table.
- **`approval_limits`**: a ceiling of AED 100,000,000 (the settings tab's range), so a typo
  with three extra zeros can't become a limit even through a path that skips the API.
- **`tenants`**: the email caps get the tab's ranges, `daily_email_cap` 1-5,000 and
  `daily_contact_email_cap` 1-10 (they were only `>= 0`). A cap of 0 would stop every email
  silently; the way to stop sending is to not approve drafts. Rows outside a range are moved
  to its nearest end first (none are, in practice: the defaults are 500 and 3).

Revision ID: 0018
Revises: 0017
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
ACTIONS = ("payment_allocation", "credit_note", "outbound_message")


def upgrade() -> None:
    op.create_table(
        "dual_approval_rules",
        sa.Column(
            "action_type",
            sa.Enum(
                *ACTIONS,
                name="dual_action_type",
                native_enum=False,
                create_constraint=True,
                length=max(len(a) for a in ACTIONS),
            ),
            nullable=False,
        ),
        sa.Column("above_amount", sa.Numeric(18, 2), nullable=False),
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
        sa.CheckConstraint(
            "action_type <> 'outbound_message'",
            name=op.f("ck_dual_approval_rules_money_actions_only"),
        ),
        sa.CheckConstraint(
            "above_amount > 0 AND above_amount <= 100000000",
            name=op.f("ck_dual_approval_rules_above_amount_range"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_dual_approval_rules_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "action_type", name=op.f("pk_dual_approval_rules")),
    )
    op.execute("ALTER TABLE dual_approval_rules ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE dual_approval_rules FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON dual_approval_rules"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )

    op.create_check_constraint(
        op.f("ck_approval_limits_max_amount_ceiling"),
        "approval_limits",
        "max_amount IS NULL OR max_amount <= 100000000",
    )

    # Move any out-of-range cap to the nearest end of its range, across every tenant (the
    # migration runs as the owner; FORCE RLS would otherwise hide every row from it).
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE tenants SET"
        " daily_email_cap = LEAST(GREATEST(daily_email_cap, 1), 5000),"
        " daily_contact_email_cap = LEAST(GREATEST(daily_contact_email_cap, 1), 10)"
        " WHERE daily_email_cap NOT BETWEEN 1 AND 5000"
        " OR daily_contact_email_cap NOT BETWEEN 1 AND 10"
    )
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f("ck_tenants_email_cap_not_negative"), "tenants", type_="check")
    op.drop_constraint(op.f("ck_tenants_contact_email_cap_not_negative"), "tenants", type_="check")
    op.create_check_constraint(
        op.f("ck_tenants_email_cap_range"), "tenants", "daily_email_cap BETWEEN 1 AND 5000"
    )
    op.create_check_constraint(
        op.f("ck_tenants_contact_email_cap_range"),
        "tenants",
        "daily_contact_email_cap BETWEEN 1 AND 10",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_tenants_contact_email_cap_range"), "tenants", type_="check")
    op.drop_constraint(op.f("ck_tenants_email_cap_range"), "tenants", type_="check")
    op.create_check_constraint(
        op.f("ck_tenants_email_cap_not_negative"), "tenants", "daily_email_cap >= 0"
    )
    op.create_check_constraint(
        op.f("ck_tenants_contact_email_cap_not_negative"),
        "tenants",
        "daily_contact_email_cap >= 0",
    )
    op.drop_constraint(
        op.f("ck_approval_limits_max_amount_ceiling"), "approval_limits", type_="check"
    )
    op.execute("DROP POLICY tenant_isolation ON dual_approval_rules")
    op.drop_table("dual_approval_rules")
