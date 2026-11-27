"""Search: past disputes and the vectors of what can be searched (BLUEPRINT 5.5 / 5.6; 3.4).

**`disputes`** (3.4 builds the table; the triage workflow, 3.6, opens new rows): one per
customer dispute. 3.4 stores the **past** ones (`corpus/disputes`, seeded by `make demo`),
which `find_similar_cases` searches. `notes` are our own analysts' case notes: they are
indexed (`tsv`) and embedded, never returned by search (defence layer 4: results are
structured fields only). `tsv` is written with the embedding (`cashflow.search.index`),
not generated: it holds the customer's name, which lives in `customers`.

**3.6 (migration 0016)**: the triage workflow opens rows from emails (`source_email_id`
UNIQUE: one dispute per email), may leave `claimed_amount` NULL (the customer named none),
and stores the agent's checked `recommendation`. **`dispute_evidence`**: every tool result
the dispute agent was shown, named inside its run by a handle (`E1`) that the
recommendation's claims must cite.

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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import BindParameter, ColumnElement
from sqlalchemy.sql.expression import cast
from sqlalchemy.types import UserDefinedType

from cashflow.db.base import Base, CreatedAt, TenantFk, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import (
    DecidedAction,
    DisputeClaimType,
    DisputeOutcome,
    DisputeStatus,
    EmbeddingSource,
    EvidenceKind,
)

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
        # 3.6: one dispute per source email (open_dispute's idempotency key; NULLs distinct).
        UniqueConstraint("tenant_id", "source_email_id"),
        Index("ix_disputes_tsv", "tsv", postgresql_using="gin"),
        CheckConstraint("length(ref) BETWEEN 1 AND 50", name="ref_length"),
        CheckConstraint(
            "claimed_amount IS NULL OR claimed_amount > 0", name="claimed_amount_positive"
        ),
        CheckConstraint(
            "delivered_on IS NULL OR delivered_on <= opened_on", name="delivered_before_opened"
        ),
        CheckConstraint(
            "recommendation IS NULL OR jsonb_typeof(recommendation) = 'object'",
            name="recommendation_is_an_object",
        ),
        CheckConstraint(
            "recommended_amount IS NULL OR recommended_amount > 0",
            name="recommended_amount_positive",
        ),
        CheckConstraint(
            "status <> 'recommended' OR recommendation IS NOT NULL",
            name="recommended_has_recommendation",
        ),
        CheckConstraint(
            "workflow_id IS NULL OR length(workflow_id) BETWEEN 1 AND 300",
            name="workflow_id_length",
        ),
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
        # 3.7: the id the current round of approvals is about (`approvals.subject_id`).
        UniqueConstraint("tenant_id", "decision_id"),
        CheckConstraint(
            "decided_amount IS NULL OR decided_amount > 0", name="decided_amount_positive"
        ),
        CheckConstraint(
            "decided_amount IS NULL OR decided_action IN ('full_credit', 'partial_credit')",
            name="decided_amount_only_for_credit",
        ),
    )

    ref: Mapped[str] = mapped_column(Text)  # the tenant's own dispute number, e.g. D-001
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    claim_type: Mapped[DisputeClaimType] = mapped_column(
        db_enum(DisputeClaimType, "dispute_claim_type")
    )
    # NULL: the customer named no amount (3.6); the row never invents one.
    claimed_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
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
    # 3.6: the delivery date from our own delivery record (signed delivery note), when known.
    # NULL = unknown: the agent can't apply a claim window and asks for the delivery note.
    delivered_on: Mapped[dt.date | None] = mapped_column(Date)
    # The checked DisputeRecommendation + the code's verdict (cashflow.disputes.agent).
    recommendation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    recommended_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    workflow_id: Mapped[str | None] = mapped_column(Text)
    # 3.7. `decision_id`: what the approvals of this round point at (subject_type
    # `credit_note`). A new round (the ERP refused the credit note before creating it, so
    # the dispute went back to `recommended`) gets a new id, so the same people may decide
    # again while every earlier decision stays in `approvals`.
    decision_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), server_default=text("uuidv7()")
    )
    # What the person approves: the recommendation as is, or as they modified it. Written
    # at step 1, so a step-2 approver approves exactly what step 1 approved.
    decided_action: Mapped[DecidedAction | None] = mapped_column(
        db_enum(DecidedAction, "decided_action")
    )
    decided_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))


class DisputeEvidence(UuidPk, TenantFk, CreatedAt, Base):
    """One tool result the dispute agent was shown (3.6). Written once, never updated.
    `excerpt` comes from the trusted source only (contract text, structured fields)."""

    __tablename__ = "dispute_evidence"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # The handle names the row inside one agent run; it is what a claim cites.
        UniqueConstraint("tenant_id", "dispute_id", "run_id", "handle"),
        ForeignKeyConstraint(["tenant_id", "dispute_id"], ["disputes.tenant_id", "disputes.id"]),
        CheckConstraint("handle ~ '^E[1-9][0-9]{0,2}$'", name="handle_format"),
        CheckConstraint("length(tool) BETWEEN 1 AND 50", name="tool_length"),
        CheckConstraint("length(ref) BETWEEN 1 AND 200", name="ref_length"),
        CheckConstraint("length(excerpt) <= 2000", name="excerpt_length"),
    )

    dispute_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    handle: Mapped[str] = mapped_column(Text)
    kind: Mapped[EvidenceKind] = mapped_column(db_enum(EvidenceKind, "evidence_kind"))
    tool: Mapped[str] = mapped_column(Text)
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # no FK: several kinds
    ref: Mapped[str] = mapped_column(Text)
    excerpt: Mapped[str] = mapped_column(Text)
    score: Mapped[Decimal | None] = mapped_column(Numeric(8, 6))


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
