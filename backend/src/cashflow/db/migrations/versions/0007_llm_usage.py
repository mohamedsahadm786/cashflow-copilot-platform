"""llm_usage: one row per LLM gateway call (cost, tokens, outcome).

docs/BLUEPRINT.md sections 5.7 and 13. A tenant table, so it gets the same forced
row-level security and `tenant_isolation` policy as every other one (migration 0002).

Revision ID: 0007
Revises: 0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "llm_usage",
        sa.Column(
            "task", _enum("llm_task", "extract", "classify", "reason", "draft"), nullable=False
        ),
        sa.Column("prompt_name", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.SmallInteger(), nullable=False),
        sa.Column(
            "tier", _enum("llm_tier", "global", "uae_managed", "uae_selfhosted"), nullable=False
        ),
        sa.Column("mode", _enum("llm_mode", "replay", "record", "live"), nullable=False),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cached_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "cost_usd", sa.Numeric(precision=12, scale=6), server_default="0", nullable=False
        ),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "status",
            _enum(
                "llm_call_status",
                "ok",
                "repaired",
                "schema_error",
                "provider_error",
                "budget_exceeded",
            ),
            nullable=False,
        ),
        sa.Column("quarantined", sa.Boolean(), nullable=False),
        sa.Column("workflow_id", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cached_tokens >= 0 AND cache_write_tokens >= 0",
            name=op.f("ck_llm_usage_tokens_not_negative"),
        ),
        sa.CheckConstraint("cost_usd >= 0", name=op.f("ck_llm_usage_cost_not_negative")),
        sa.CheckConstraint("latency_ms >= 0", name=op.f("ck_llm_usage_latency_not_negative")),
        sa.CheckConstraint(
            "prompt_version >= 1", name=op.f("ck_llm_usage_prompt_version_positive")
        ),
        sa.CheckConstraint(
            "mode <> 'replay' OR cost_usd = 0", name=op.f("ck_llm_usage_replay_is_free")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_llm_usage_tenant_id"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_usage")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_llm_usage_tenant_id_id")),
    )
    op.create_index(
        "ix_llm_usage_tenant_id_created_at", "llm_usage", ["tenant_id", "created_at"], unique=False
    )
    # Same isolation as every tenant table (0002): forced, fails closed without a tenant.
    op.execute("ALTER TABLE llm_usage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE llm_usage FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON llm_usage"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP POLICY tenant_isolation ON llm_usage")
    op.drop_index("ix_llm_usage_tenant_id_created_at", table_name="llm_usage")
    op.drop_table("llm_usage")
