"""email_messages: the `classified` status and the classifier's columns (phase 3.2).

The classifier (3.2) sorts an email before the extractor (3.3) reads it for facts. None of
the 3.1 statuses fits "sorted, not yet read": `extracted` would claim facts that don't exist.
So `email_status` gets `classified` (10 characters: the column keeps its VARCHAR(12); only
the CHECK changes), and two nullable columns record what the classifier said besides the
class and language: its stated confidence (stored for a future calibration, never used for
routing) and `classified_by` (`classify_email@v1 claude-haiku-5-5`), because a calibration
is per prompt version and model.

Revision ID: 0012
Revises: 0011
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS_CHECK = "ck_email_messages_email_status"
CONFIDENCE_CHECK = "ck_email_messages_classification_confidence_range"
BEFORE = ("fetched", "extracted", "needs_review", "processed")
AFTER = ("fetched", "classified", "extracted", "needs_review", "processed")


def _check(values: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint(op.f(STATUS_CHECK), "email_messages", type_="check")
    op.create_check_constraint(op.f(STATUS_CHECK), "email_messages", _check(AFTER))
    op.add_column(
        "email_messages",
        sa.Column("classification_confidence", sa.Numeric(4, 3), nullable=True),
    )
    op.add_column("email_messages", sa.Column("classified_by", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f(CONFIDENCE_CHECK),
        "email_messages",
        "classification_confidence IS NULL OR classification_confidence BETWEEN 0 AND 1",
    )


def downgrade() -> None:
    # A classified email goes back to `fetched` (its class and language stay). Under FORCE
    # row-level security the owner sees no tenant's rows, so FORCE is off for this
    # transaction only (as in 0004): DDL is transactional, it can't stay off by accident.
    op.execute("ALTER TABLE email_messages NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE email_messages SET status = 'fetched' WHERE status = 'classified'")
    op.execute("ALTER TABLE email_messages FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(CONFIDENCE_CHECK), "email_messages", type_="check")
    op.drop_column("email_messages", "classified_by")
    op.drop_column("email_messages", "classification_confidence")
    op.drop_constraint(op.f(STATUS_CHECK), "email_messages", type_="check")
    op.create_check_constraint(op.f(STATUS_CHECK), "email_messages", _check(BEFORE))
