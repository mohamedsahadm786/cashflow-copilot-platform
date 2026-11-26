"""Search: past disputes and the vectors of what can be searched (BLUEPRINT 5.5 / 5.6; 3.4).

**`disputes`** (3.4 builds the table; the triage workflow, 3.6, opens new rows): one per
customer dispute. 3.4 stores the **past** ones (`corpus/disputes`, seeded by `make demo`),
which `find_similar_cases` searches. `notes` are our own analysts' case notes: they are
indexed (`tsv`) and embedded, never returned by search (defence layer 4: results are
structured fields only). `tsv` is written with the embedding (`cashflow.search.index`),
not generated: it holds the customer's name, which lives in `customers`.

**`embeddings`**: one vector per searchable thing per model. `content_sha256` is the hash of
the exact text embedded: the same text is never embedded twice by the same model, and a
changed text is. `source_id` points at an email or a dispute (`source_kind`), so it has no
foreign key: search joins every hit back to its source row, so a vector whose source is gone
(or no longer searchable) is never returned.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import TSVECTOR, UUID
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import BindParameter, ColumnElement
from sqlalchemy.sql.expression import cast
from sqlalchemy.types import UserDefinedType

from cashflow.db.base import Base, CreatedAt, Money, TenantFk, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import DisputeClaimType, DisputeOutcome, DisputeStatus, EmbeddingSource

# The chosen model's dimension (models.toml [embedding].dim; checked by a unit test). A new
# model with another dimension needs a migration: the column type and its HNSW index change.
EMBEDDING_DIM = 1024
# HNSW build settings (pgvector's defaults, written out): m = links per node, ef_construction
# = candidates kept while building. Thousands of rows per tenant need nothing bigger.
HNSW_M = 16
HNSW_EF_CONSTRUCTION = 64


class Vector(UserDefinedType[list[float]]):
    """pgvector's `vector(n)`, without the pgvector package: a list of floats, sent as its
    text form (`[0.1,0.2]`) and cast in SQL, so no driver codec is needed."""

    cache_ok = True

    def __init__(self, dim: int | None = None) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return "VECTOR" if self.dim is None else f"VECTOR({self.dim})"

    def bind_expression(self, bindvalue: BindParameter[Any]) -> ColumnElement[Any]:
        return cast(cast(bindvalue, Text), self)

    def bind_processor(self, dialect: Any) -> Any:
        def process(value: list[float] | None) -> str | None:
            return None if value is None else vector_literal(value)

        return process

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        def process(value: str | None) -> list[float] | None:
            return None if value is None else [float(x) for x in value.strip("[]").split(",")]

        return process


# Reflection (Alembic's "do the models match the database" check) reads `vector(1024)` back
# as Vector(1024) instead of an unknown type.
ischema_names["vector"] = Vector


def vector_literal(values: list[float] | tuple[float, ...]) -> str:
    """`[0.1,0.2]`: pgvector's input form. `repr` keeps every digit of each float."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class Dispute(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "disputes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "ref"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.id"]),
        # NO ACTION: an email that opened a dispute is evidence; it can't be deleted first.
        ForeignKeyConstraint(
            ["tenant_id", "source_email_id"], ["email_messages.tenant_id", "email_messages.id"]
        ),
        Index(None, "tenant_id", "customer_id"),
        Index(None, "tenant_id", "invoice_id"),
        Index(None, "tenant_id", "source_email_id"),
        Index("ix_disputes_tsv", "tsv", postgresql_using="gin"),
        CheckConstraint("length(ref) BETWEEN 1 AND 50", name="ref_length"),
        CheckConstraint("claimed_amount > 0", name="claimed_amount_positive"),
        CheckConstraint(
            "resolved_amount IS NULL OR resolved_amount >= 0", name="resolved_amount_not_negative"
        ),
        CheckConstraint(
            "resolved_on IS NULL OR resolved_on >= opened_on", name="resolved_after_opened"
        ),
        # A closed dispute says how it ended; an open one doesn't yet.
        CheckConstraint(
            "(outcome IS NOT NULL) = (status IN ('resolved', 'closed_no_action'))",
            name="outcome_iff_closed",
        ),
        CheckConstraint("length(notes) <= 20000", name="notes_length"),
    )

    ref: Mapped[str] = mapped_column(Text)  # the tenant's own dispute number, e.g. D-001
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    claim_type: Mapped[DisputeClaimType] = mapped_column(
        db_enum(DisputeClaimType, "dispute_claim_type")
    )
    claimed_amount: Mapped[Money]
    status: Mapped[DisputeStatus] = mapped_column(
        db_enum(DisputeStatus, "dispute_status"), server_default=DisputeStatus.OPEN.value
    )
    outcome: Mapped[DisputeOutcome | None] = mapped_column(
        db_enum(DisputeOutcome, "dispute_outcome")
    )
    resolved_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    opened_on: Mapped[dt.date] = mapped_column(Date)
    resolved_on: Mapped[dt.date | None] = mapped_column(Date)
    # Our analysts' case notes: searched, never returned by search.
    notes: Mapped[str] = mapped_column(Text, server_default="")
    tsv: Mapped[Any | None] = mapped_column(TSVECTOR)


class Embedding(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "embeddings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "source_kind", "source_id", "model"),
        # The cache: "has this tenant already embedded exactly this text with this model?"
        Index(None, "tenant_id", "model", "content_sha256"),
        Index(
            "ix_embeddings_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": HNSW_M, "ef_construction": HNSW_EF_CONSTRUCTION},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="content_sha256_format"),
        CheckConstraint("length(model) BETWEEN 1 AND 200", name="model_length"),
    )

    source_kind: Mapped[EmbeddingSource] = mapped_column(
        db_enum(EmbeddingSource, "embedding_source")
    )
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    content_sha256: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
