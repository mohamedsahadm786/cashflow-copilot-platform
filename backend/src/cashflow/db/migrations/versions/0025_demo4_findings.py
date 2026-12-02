"""Two columns for the Demo 4 walkthrough findings (2 Dec 2026).

**Finding 4** — `outbound_messages.original_subject` / `original_body`: set by the **first** edit of a
draft to the text as drafted (the model's checked draft, or the reviewed template), never
changed afterwards. The approver sees a before/after diff of the edit, and the edited text
must pass the same code checks as the draft before anyone may approve it. Both NULL = never
edited; both set together (CHECK), and only on an edited message.

**Finding 6** — `collection_cases.evaluated_on`: the UAE date the case was last evaluated
(the scan's "today", e.g. `make collections-scan TODAY=2026-11-15`). The case page shows
the days overdue **as of** that date next to it, so a demo scanned "as of" another day
doesn't read as a contradiction. NULL = never evaluated yet.

Revision ID: 0025
Revises: 0024
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | Sequence[str] | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

M = "outbound_messages"
C = "collection_cases"


def upgrade() -> None:
    op.add_column(C, sa.Column("evaluated_on", sa.Date(), nullable=True))
    op.add_column(M, sa.Column("original_subject", sa.Text(), nullable=True))
    op.add_column(M, sa.Column("original_body", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f(f"ck_{M}_original_both_or_neither"),
        M,
        "(original_subject IS NULL) = (original_body IS NULL)",
    )
    op.create_check_constraint(
        op.f(f"ck_{M}_original_only_if_edited"),
        M,
        "original_body IS NULL OR edited_by IS NOT NULL",
    )
    op.create_check_constraint(
        op.f(f"ck_{M}_original_length"),
        M,
        "original_body IS NULL OR (length(original_subject) BETWEEN 1 AND 300"
        " AND length(original_body) BETWEEN 1 AND 20000)",
    )


def downgrade() -> None:
    for name in ("original_length", "original_only_if_edited", "original_both_or_neither"):
        op.drop_constraint(op.f(f"ck_{M}_{name}"), M, type_="check")
    op.drop_column(M, "original_body")
    op.drop_column(M, "original_subject")
    op.drop_column(C, "evaluated_on")
