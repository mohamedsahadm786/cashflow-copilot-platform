"""Contracts and policies uploaded from the web app: `document_uploads` (P2-11, ADR-044).

- **`document_uploads`** (tenant table, forced RLS): one PDF a person uploaded, from the moment
  it is stored (`queued`) through `indexing` to `ready` (its `documents` row and tree exist:
  `document_id`, `ON DELETE CASCADE`, so a deleted document takes its upload row with it) or
  `failed` (a short `failure_reason`, required exactly then). Composite FKs to the tenant's
  customer (MSA only, CHECK), to the document it replaces (`replaces_document_id`, NO
  ACTION: a delete clears the pointer first), and to the user who uploaded it.
- Partial unique indexes: one live (not failed) upload per file (`sha256`); one upload in
  flight (`queued`/`indexing`) per customer and per replaced document.
- CHECKs: the size (1 byte to 10 MB), pages (1-2000, as `documents`), the file name (1-200
  characters) and the typed title (1-300; NULL = the PDF's own title) lengths, the SHA-256's form.

The app role's privileges come from the default privileges of the database setup (as every
table since 0001); no lookup function reads this table.

Revision ID: 0032
Revises: 0031
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | Sequence[str] | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
IN_FLIGHT = "status IN ('queued', 'indexing')"
T = "document_uploads"


def _now(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=max(len(v) for v in values),
    )


def upgrade() -> None:
    op.create_table(
        T,
        sa.Column("kind", _enum("document_kind", "msa", "policy"), nullable=False),
        sa.Column("customer_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column(
            "status",
            _enum("document_upload_status", "queued", "indexing", "ready", "failed"),
            nullable=False,
        ),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("replaces_document_id", sa.UUID(), nullable=True),
        sa.Column("document_id", sa.UUID(), nullable=True),
        sa.Column("uploaded_by", sa.UUID(), nullable=False),
        sa.Column("id", sa.UUID(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "(kind = 'msa') = (customer_id IS NOT NULL)", name=op.f(f"ck_{T}_customer_iff_msa")
        ),
        sa.CheckConstraint("length(title) BETWEEN 1 AND 300", name=op.f(f"ck_{T}_title_length")),
        sa.CheckConstraint(
            "length(file_name) BETWEEN 1 AND 200", name=op.f(f"ck_{T}_file_name_length")
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f(f"ck_{T}_sha256_format")),
        sa.CheckConstraint(
            f"size_bytes BETWEEN 1 AND {MAX_UPLOAD_BYTES}", name=op.f(f"ck_{T}_size_range")
        ),
        sa.CheckConstraint("page_count BETWEEN 1 AND 2000", name=op.f(f"ck_{T}_page_count_range")),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name=op.f(f"ck_{T}_reason_iff_failed"),
        ),
        sa.CheckConstraint(
            "length(failure_reason) BETWEEN 1 AND 500", name=op.f(f"ck_{T}_reason_length")
        ),
        sa.CheckConstraint(
            "(status = 'ready') = (document_id IS NOT NULL)",
            name=op.f(f"ck_{T}_document_iff_ready"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f(f"fk_{T}_tenant_id_customer_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name=op.f(f"fk_{T}_tenant_id_document_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "replaces_document_id"],
            ["documents.tenant_id", "documents.id"],
            name=op.f(f"fk_{T}_tenant_id_replaces_document_id"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "uploaded_by"],
            ["users.tenant_id", "users.id"],
            name=op.f(f"fk_{T}_tenant_id_uploaded_by"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{T}_tenant_id"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{T}")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f(f"uq_{T}_tenant_id_id")),
    )
    for column in ("customer_id", "document_id", "replaces_document_id", "uploaded_by"):
        op.create_index(op.f(f"ix_{T}_tenant_id_{column}"), T, ["tenant_id", column])
    op.create_index(
        "uq_document_uploads_live_sha256",
        T,
        ["tenant_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("status <> 'failed'"),
    )
    op.create_index(
        "uq_document_uploads_customer_in_flight",
        T,
        ["tenant_id", "customer_id"],
        unique=True,
        postgresql_where=sa.text(IN_FLIGHT),
    )
    op.create_index(
        "uq_document_uploads_replacing_in_flight",
        T,
        ["tenant_id", "replaces_document_id"],
        unique=True,
        postgresql_where=sa.text(IN_FLIGHT),
    )
    op.execute(f"ALTER TABLE {T} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {T} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {T}"
        f" USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
    )


def downgrade() -> None:
    op.execute(f"DROP POLICY tenant_isolation ON {T}")
    op.drop_table(T)
