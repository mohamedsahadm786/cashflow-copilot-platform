"""The "needs a person" inbox (3.9): an index on `audit_log (tenant_id, subject_id)`.

The inbox says *why* each email waits for a person (`unverified_sender`, a classifier
refusal, facts that didn't pass the grounding check, too large to read). That reason is
written where it happened, in the email's own audit row (`email.sender_unverified`,
`email.classification_failed`, `email.facts_rejected`, `email.rejected_too_large`); there is
no second copy to drift. Reading it per page of 50 emails is "the latest audit row of each
of these subjects": without this index Postgres scans every audit row of the tenant, which
grows with every action of every user. Append-only rows, so the index only ever grows with
the table; the hash chain is untouched.

Revision ID: 0020
Revises: 0019
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        op.f("ix_audit_log_tenant_id_subject_id"), "audit_log", ["tenant_id", "subject_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_audit_log_tenant_id_subject_id"), table_name="audit_log")
