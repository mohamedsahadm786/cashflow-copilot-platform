"""Strict dual approval (3.7b follow-up, approved 28 Nov 2026): `tenants.dual_approval_strict`.

Above a tenant's dual-approval amount (`dual_approval_rules`, 0018) two different people must
approve. **Strict** (the default) adds: *both* must be within their own limit for that amount
("any two authorised signatories"). A first approval by someone whose limit doesn't cover the
amount is refused instead of being recorded as step 1. Off = the 0018 behaviour (over your
limit → step 1, a higher limit finishes). Below the dual amount nothing changes.

Existing tenants get TRUE like new ones (the server default). Step-1 rows recorded before
this column existed are left as they are: the finisher still has to be within their limit.

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column(
            "dual_approval_strict",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("tenants", "dual_approval_strict")
