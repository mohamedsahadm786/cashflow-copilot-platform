"""Where a tenant's invoice number format came from (fix list P2-17):
`tenants.invoice_number_pattern_source`.

- `default`: the shipped `INV-\\d{4}-\\d{4}`, never chosen by anyone. The ERP sync may
  replace it with the shape of the tenant's own invoice numbers (`cashflow.invoices.numbering
  .infer_pattern`; the live run of 22 Dec: Odoo numbers a new company's invoices
  `INV/2026/00001`).
- `erp`: read from the synced invoices, once. Never inferred again.
- `admin`: set by a tenant admin in Settings. Never overwritten by a sync.

Existing tenants whose pattern is not the default already had it set by someone: `admin`.
The rest keep `default`.

Revision ID: 0034
Revises: 0033
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | Sequence[str] | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_PATTERN = r"INV-\d{4}-\d{4}"


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column(
            "invoice_number_pattern_source",
            sa.Text(),
            server_default="default",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_tenants_invoice_number_pattern_source_known"),
        "tenants",
        "invoice_number_pattern_source IN ('default', 'erp', 'admin')",
    )
    # Across every tenant (the migration runs as the owner; FORCE RLS would hide the rows).
    op.execute("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY")
    # A fixed literal (standard_conforming_strings: the backslashes are kept as written).
    op.execute(
        "UPDATE tenants SET invoice_number_pattern_source = 'admin'"
        f" WHERE invoice_number_pattern <> '{DEFAULT_PATTERN}'"
    )
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_tenants_invoice_number_pattern_source_known"), "tenants", type_="check"
    )
    op.drop_column("tenants", "invoice_number_pattern_source")
