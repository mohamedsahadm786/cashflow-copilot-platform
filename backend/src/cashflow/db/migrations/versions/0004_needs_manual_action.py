"""payment_allocations.status gets `needs_manual_action` (docs/BLUEPRINT.md section 7, rule 3).

A proposal above every approval limit in the tenant can't be approved in our app. It leaves
the review queue with this status, and an `ar_tasks` row (kind `manual_action`) tells the
team to handle it in the ERP. The value is 19 characters, like `awaiting_controller`, so
the column keeps its VARCHAR(19); only the CHECK constraint changes.

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# op.f(): the name is already final; without it the naming convention adds "ck_..." twice.
NAME = "ck_payment_allocations_allocation_status"
BEFORE = (
    "proposed",
    "pending_review",
    "awaiting_controller",
    "approved",
    "applied",
    "rejected",
    "superseded",
)
AFTER = (*BEFORE, "needs_manual_action")


def _check(values: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint(op.f(NAME), "payment_allocations", type_="check")
    op.create_check_constraint(op.f(NAME), "payment_allocations", _check(AFTER))


def downgrade() -> None:
    # Rows in the new status can't exist under the old rule: send them back to review, in
    # every tenant. Under FORCE row-level security the owner sees no tenant's rows (no
    # app.tenant_id here), so the UPDATE would silently change 0 rows. FORCE is switched off
    # for this transaction only: DDL is transactional, so it can't stay off by accident.
    op.execute("ALTER TABLE payment_allocations NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE payment_allocations SET status = 'pending_review'"
        " WHERE status = 'needs_manual_action'"
    )
    op.execute("ALTER TABLE payment_allocations FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(NAME), "payment_allocations", type_="check")
    op.create_check_constraint(op.f(NAME), "payment_allocations", _check(BEFORE))
