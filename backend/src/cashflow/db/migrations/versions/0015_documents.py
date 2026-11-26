"""Contracts and policies with their section trees: `documents`, `document_nodes` (3.5).

- **`documents`** (BLUEPRINT 5.6): one stored PDF of the tenant, an MSA (`customer_id`, a
  composite FK to the tenant's customer, NO ACTION) or a policy (no customer; a CHECK ties
  the two). `object_key` must be `tenants/{tenant_id}/documents/{sha256}.pdf` (CHECK):
  the storage prefix rule of CLAUDE.md, held by the database too. `UNIQUE (tenant, sha256)`.
- **`document_nodes`**: the PageIndex tree (ADR-009). Composite FKs to the document and to
  the parent node, `ON DELETE CASCADE` (a tree is rebuilt by deleting it); `UNIQUE (tenant,
  document, section_no)` and `(tenant, document, position)`; CHECKs on the section number's
  form, the page range, the depth (1 = top level, and only top-level nodes have no parent);
  an index on `(tenant, summary_key)` for the summary cache; `tsv`, a STORED generated column
  over title + text in the `english` and `arabic` configurations (as `email_messages.tsv`),
  GIN-indexed, for the eval's chunk-search comparison.
- **`embeddings.source_kind`** accepts `document_node` (the column grows to 13 characters).

Forced RLS with the `tenant_isolation` policy on both tables.

Revision ID: 0015
Revises: 0014
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
SOURCE_CHECK = "ck_embeddings_embedding_source"
SOURCES_BEFORE = ("email", "dispute")
SOURCES_AFTER = (*SOURCES_BEFORE, "document_node")
NODE_TEXT = "coalesce(title, '') || ' ' || coalesce(text, '')"
NODE_TSV = (
    f"to_tsvector('english'::regconfig, {NODE_TEXT})"
    f" || to_tsvector('arabic'::regconfig, {NODE_TEXT})"
)
SECTION_NO_PATTERN = r"^(cover|p[1-9][0-9]{0,3}|[1-9][0-9]{0,2}(\.[0-9]{1,3}){0,5})$"


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _base_columns() -> list[sa.Column[object]]:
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
    op.drop_constraint(op.f(SOURCE_CHECK), "embeddings", type_="check")
    op.alter_column(
        "embeddings",
        "source_kind",
        type_=sa.String(length=max(len(v) for v in SOURCES_AFTER)),
        existing_nullable=False,
    )
    op.create_check_constraint(op.f(SOURCE_CHECK), "embeddings", _in("source_kind", SOURCES_AFTER))

    op.create_table(
        "documents",
        sa.Column(
            "kind",
            sa.Enum(
                "msa",
                "policy",
                name="document_kind",
                native_enum=False,
                create_constraint=True,
                length=6,
            ),
            nullable=False,
        ),
        sa.Column("customer_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("parser_version", sa.Integer(), nullable=False),
        *_base_columns(),
        sa.CheckConstraint(
            "(kind = 'msa') = (customer_id IS NOT NULL)",
            name=op.f("ck_documents_customer_iff_msa"),
        ),
        sa.CheckConstraint(
            "length(title) BETWEEN 1 AND 300", name=op.f("ck_documents_title_length")
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_documents_sha256_format")),
        sa.CheckConstraint(
            "object_key = 'tenants/' || tenant_id::text || '/documents/' || sha256 || '.pdf'",
            name=op.f("ck_documents_object_key_in_tenant_prefix"),
        ),
        sa.CheckConstraint(
            "page_count BETWEEN 1 AND 2000", name=op.f("ck_documents_page_count_range")
        ),
        sa.CheckConstraint(
            "parser_version >= 1", name=op.f("ck_documents_parser_version_positive")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_documents_tenant_id"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_documents_tenant_id_customer_id"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_documents_tenant_id_id")),
        sa.UniqueConstraint("tenant_id", "sha256", name=op.f("uq_documents_tenant_id_sha256")),
    )
    op.create_index(
        op.f("ix_documents_tenant_id_customer_id"), "documents", ["tenant_id", "customer_id"]
    )
    _rls("documents")

    op.create_table(
        "document_nodes",
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("section_no", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("summary_key", sa.Text(), nullable=False),
        sa.Column("summary_prompt", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=False),
        sa.Column("page_end", sa.Integer(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column(
            "tsv", postgresql.TSVECTOR(), sa.Computed(NODE_TSV, persisted=True), nullable=True
        ),
        *_base_columns(),
        sa.CheckConstraint(
            f"section_no ~ '{SECTION_NO_PATTERN}'",
            name=op.f("ck_document_nodes_section_no_format"),
        ),
        sa.CheckConstraint(
            "length(title) BETWEEN 1 AND 300", name=op.f("ck_document_nodes_title_length")
        ),
        sa.CheckConstraint(
            "length(summary) BETWEEN 1 AND 1000", name=op.f("ck_document_nodes_summary_length")
        ),
        sa.CheckConstraint("length(text) <= 100000", name=op.f("ck_document_nodes_text_length")),
        sa.CheckConstraint(
            "page_start >= 1 AND page_end >= page_start",
            name=op.f("ck_document_nodes_page_range"),
        ),
        sa.CheckConstraint("depth BETWEEN 1 AND 6", name=op.f("ck_document_nodes_depth_range")),
        sa.CheckConstraint(
            "(depth = 1) = (parent_id IS NULL)", name=op.f("ck_document_nodes_parent_iff_nested")
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_document_nodes_position_not_negative")),
        sa.CheckConstraint(
            "summary_key ~ '^[0-9a-f]{64}$'", name=op.f("ck_document_nodes_summary_key_format")
        ),
        sa.CheckConstraint(
            "length(summary_prompt) BETWEEN 1 AND 100",
            name=op.f("ck_document_nodes_summary_prompt_length"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_document_nodes_tenant_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name=op.f("fk_document_nodes_tenant_id_document_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            ["document_nodes.tenant_id", "document_nodes.id"],
            name=op.f("fk_document_nodes_tenant_id_parent_id"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_nodes")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_document_nodes_tenant_id_id")),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "section_no",
            name=op.f("uq_document_nodes_tenant_id_document_id_section_no"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "position",
            name=op.f("uq_document_nodes_tenant_id_document_id_position"),
        ),
    )
    op.create_index(
        op.f("ix_document_nodes_tenant_id_parent_id"), "document_nodes", ["tenant_id", "parent_id"]
    )
    op.create_index(
        op.f("ix_document_nodes_tenant_id_summary_key"),
        "document_nodes",
        ["tenant_id", "summary_key"],
    )
    op.create_index("ix_document_nodes_tsv", "document_nodes", ["tsv"], postgresql_using="gin")
    _rls("document_nodes")


def downgrade() -> None:
    for table in ("document_nodes", "documents"):
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.drop_table(table)
    # Section vectors can't stay under the old CHECK; they are derived index data (the eval's
    # comparison) and go with the feature. FORCE is off for this transaction only (as 0014).
    op.execute("ALTER TABLE embeddings NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM embeddings WHERE source_kind = 'document_node'")
    op.execute("ALTER TABLE embeddings FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f(SOURCE_CHECK), "embeddings", type_="check")
    op.alter_column(
        "embeddings",
        "source_kind",
        type_=sa.String(length=max(len(v) for v in SOURCES_BEFORE)),
        existing_nullable=False,
    )
    op.create_check_constraint(op.f(SOURCE_CHECK), "embeddings", _in("source_kind", SOURCES_BEFORE))
