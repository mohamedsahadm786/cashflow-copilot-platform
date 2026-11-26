"""Hybrid search (phase 3.4): disputes, embeddings, full-text vectors, the `embed` task.

- **`disputes`** (BLUEPRINT 5.5): the table the triage workflow (3.6) will write; 3.4 stores
  the past disputes in it. Composite FKs to the tenant's customer, invoice and source email
  (NO ACTION), forced RLS, a CHECK that a closed dispute has an outcome and an open one has
  none. `tsv` is written by the indexer (it holds the customer's name, from `customers`).
- **`embeddings`** (BLUEPRINT 5.6): `vector(1024)` = BAAI/bge-m3 (ADR-025, §22 q4), one row
  per (tenant, source kind, source, model); an HNSW index for cosine distance with
  pgvector's default build settings written out (`m = 16`, `ef_construction = 64`); an index
  on (tenant, model, content_sha256) for the "already embedded this text" cache. Forced RLS.
- **`email_messages.tsv`**: deferred from 3.1a. A STORED generated column over the subject
  and body, so every write keeps it right without code. Both the `english` and the `arabic`
  text-search configurations index the same text (the corpus has English, Arabic and
  bilingual mail, and `language` is only known after the classifier): a query is parsed
  with one of the two (`cashflow.search.hybrid`) and matches its half. GIN indexes on both
  `tsv` columns.
- **`llm_usage.task`** accepts `embed` (one row per `LlmGateway.embed` call, $0).

The `vector` extension is created by the database's init script (a superuser), not here.

Revision ID: 0014
Revises: 0013
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
DIM = 1024  # BAAI/bge-m3 (models.toml [embedding].dim)
TASK_CHECK = "ck_llm_usage_llm_task"
TASKS_BEFORE = ("extract", "classify", "reason", "draft")
TASKS_AFTER = (*TASKS_BEFORE, "embed")
EMAIL_TEXT = "coalesce(subject, '') || ' ' || coalesce(body_text, '')"
EMAIL_TSV = (
    f"to_tsvector('english'::regconfig, {EMAIL_TEXT})"
    f" || to_tsvector('arabic'::regconfig, {EMAIL_TEXT})"
)
CLAIM_TYPES = (
    "damaged_goods",
    "pricing_error",
    "quantity_mismatch",
    "delivery_delay",
    "service_quality",
    "duplicate_billing",
    "other",
)
STATUSES = (
    "open",
    "investigating",
    "recommended",
    "awaiting_controller",
    "approved",
    "rejected",
    "resolved",
    "closed_no_action",
    "needs_manual_action",
)
OUTCOMES = ("credit_note", "partial_credit", "invoice_correction", "no_action")


class _Vector(sa.types.UserDefinedType[Any]):
    """pgvector's column type, as this migration creates it (no import of app code)."""

    cache_ok = True

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return f"VECTOR({self.dim})"


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(v) for v in values),
    )


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def _tasks(values: tuple[str, ...]) -> str:
    return "task IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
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
    ]


def upgrade() -> None:
    op.drop_constraint(op.f(TASK_CHECK), "llm_usage", type_="check")
    op.create_check_constraint(op.f(TASK_CHECK), "llm_usage", _tasks(TASKS_AFTER))

    op.create_table(
        "disputes",
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("customer_id", sa.UUID(), nullable=False),
        sa.Column("invoice_id", sa.UUID(), nullable=True),
        sa.Column("source_email_id", sa.UUID(), nullable=True),
        sa.Column("claim_type", _enum("dispute_claim_type", *CLAIM_TYPES), nullable=False),
        sa.Column("claimed_amount", sa.Numeric(18, 2), nullable=False),
        sa.Column(
            "status",
            _enum("dispute_status", *STATUSES),
            server_default="open",
            nullable=False,
        ),
        sa.Column("outcome", _enum("dispute_outcome", *OUTCOMES), nullable=True),
        sa.Column("resolved_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("opened_on", sa.Date(), nullable=False),
        sa.Column("resolved_on", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("tsv", postgresql.TSVECTOR(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("length(ref) BETWEEN 1 AND 50", name=op.f("ck_disputes_ref_length")),
        sa.CheckConstraint("claimed_amount > 0", name=op.f("ck_disputes_claimed_amount_positive")),
        sa.CheckConstraint(
            "resolved_amount IS NULL OR resolved_amount >= 0",
            name=op.f("ck_disputes_resolved_amount_not_negative"),
        ),
        sa.CheckConstraint(
            "resolved_on IS NULL OR resolved_on >= opened_on",
            name=op.f("ck_disputes_resolved_after_opened"),
        ),
        sa.CheckConstraint(
            "(outcome IS NOT NULL) = (status IN ('resolved', 'closed_no_action'))",
            name=op.f("ck_disputes_outcome_iff_closed"),
        ),
        sa.CheckConstraint("length(notes) <= 20000", name=op.f("ck_disputes_notes_length")),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_disputes_tenant_id"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_disputes_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            ["invoices.tenant_id", "invoices.id"],
            name=op.f("fk_disputes_tenant_id_invoice_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "source_email_id"],
            ["email_messages.tenant_id", "email_messages.id"],
            name=op.f("fk_disputes_tenant_id_source_email_id"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_disputes")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_disputes_tenant_id_id")),
        sa.UniqueConstraint("tenant_id", "ref", name=op.f("uq_disputes_tenant_id_ref")),
    )
    op.create_index(
        op.f("ix_disputes_tenant_id_customer_id"), "disputes", ["tenant_id", "customer_id"]
    )
    op.create_index(
        op.f("ix_disputes_tenant_id_invoice_id"), "disputes", ["tenant_id", "invoice_id"]
    )
    op.create_index(
        op.f("ix_disputes_tenant_id_source_email_id"), "disputes", ["tenant_id", "source_email_id"]
    )
    op.create_index("ix_disputes_tsv", "disputes", ["tsv"], postgresql_using="gin")
    _rls("disputes")

    op.create_table(
        "embeddings",
        sa.Column("source_kind", _enum("embedding_source", "email", "dispute"), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("embedding", _Vector(DIM), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_embeddings_content_sha256_format")
        ),
        sa.CheckConstraint(
            "length(model) BETWEEN 1 AND 200", name=op.f("ck_embeddings_model_length")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_embeddings_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_embeddings")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_embeddings_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "source_kind",
            "source_id",
            "model",
            name=op.f("uq_embeddings_tenant_id_source_kind_source_id_model"),
        ),
    )
    op.create_index(
        op.f("ix_embeddings_tenant_id_model_content_sha256"),
        "embeddings",
        ["tenant_id", "model", "content_sha256"],
    )
    op.create_index(
        "ix_embeddings_embedding_hnsw",
        "embeddings",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    _rls("embeddings")

    op.add_column(
        "email_messages",
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed(EMAIL_TSV, persisted=True),
            nullable=True,
        ),
    )
    op.create_index("ix_email_messages_tsv", "email_messages", ["tsv"], postgresql_using="gin")


def downgrade() -> None:
    op.drop_index("ix_email_messages_tsv", table_name="email_messages")
    op.drop_column("email_messages", "tsv")
    for table in ("embeddings", "disputes"):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.drop_table(table)
    # Embedding usage rows can't stay under the old CHECK; they cost $0 and go with the
    # feature. FORCE is off for this transaction only, as in 0012 (DDL is transactional).
    op.execute("ALTER TABLE llm_usage NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM llm_usage WHERE task = 'embed'")
    op.execute("ALTER TABLE llm_usage FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(TASK_CHECK), "llm_usage", type_="check")
    op.create_check_constraint(op.f(TASK_CHECK), "llm_usage", _tasks(TASKS_BEFORE))
