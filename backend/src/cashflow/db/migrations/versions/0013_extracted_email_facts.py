"""extracted_email_facts: what the quarantined extractor read from an email (phase 3.3).

One row per email: the `EmailFacts` answer (`facts`, quoted text included, for a person),
whether it passed the grounding check (`is_valid`), why not (`validation_errors`), and
which prompt version and model wrote it. A tenant table with forced RLS, like every other
(0002, 0011). The email's `status` values already include `extracted` (0011), so the
status CHECK doesn't change.

Revision ID: 0013
Revises: 0012
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
TABLE = "extracted_email_facts"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("email_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False),
        sa.Column("facts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_valid", sa.Boolean(), nullable=False),
        sa.Column(
            "validation_errors",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("extractor_model", sa.Text(), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "schema_version >= 1", name=op.f("ck_extracted_email_facts_schema_version_positive")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(facts) = 'object'",
            name=op.f("ck_extracted_email_facts_facts_is_an_object"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(validation_errors) = 'array'",
            name=op.f("ck_extracted_email_facts_validation_errors_is_a_list"),
        ),
        sa.CheckConstraint(
            "length(extractor_model) BETWEEN 1 AND 200",
            name=op.f("ck_extracted_email_facts_extractor_model_length"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_extracted_email_facts_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "email_id"],
            ["email_messages.tenant_id", "email_messages.id"],
            name=op.f("fk_extracted_email_facts_tenant_id_email_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extracted_email_facts")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_extracted_email_facts_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id", "email_id", name=op.f("uq_extracted_email_facts_tenant_id_email_id")
        ),
    )
    op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {TABLE}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def downgrade() -> None:
    # An extracted email goes back to `classified` (its facts are gone with the table).
    # FORCE is off for this transaction only, as in 0012 (DDL is transactional).
    op.execute("ALTER TABLE email_messages NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE email_messages SET status = 'classified' WHERE status = 'extracted'")
    op.execute("ALTER TABLE email_messages FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY tenant_isolation ON {TABLE}")
    op.drop_table(TABLE)
