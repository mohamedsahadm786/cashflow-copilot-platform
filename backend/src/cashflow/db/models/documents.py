"""Contracts and policies, and their section trees (BLUEPRINT 5.6; phase 3.5, ADR-009).

**`documents`**: one row per stored PDF of the tenant: a customer's MSA (`kind = msa`,
`customer_id` set) or one of the tenant's own policies (`kind = policy`, no customer). The
PDF itself is in object storage at `object_key` = `tenants/{t}/documents/{sha256}.pdf`: the
key is the content's hash, so storing the same file twice is one object and one row
(`UNIQUE (tenant_id, sha256)`). `parser_version` says which version of
`cashflow.documents.parse` built the tree: a new parser rebuilds it on the next indexing run.

**`document_nodes`**: the PageIndex tree, one row per section (`7`, `7.3`), plus `cover`
(what comes before the first numbered heading) or, for a PDF with no numbered headings at
all, one node per page (`p1`, `p2`, ...). Each node keeps **its own text** only (a parent's
subsections are its children), its page range, its depth (1 = a top-level section) and
`position` (reading order in the document). `summary` (<= 60 words, `summarize_section`)
is what the navigating model reads instead of the text; `summary_key` (the SHA-256 of the
summarizer's exact input) and `summary_prompt` (`summarize_section@v1`) are the cache key:
the same input under the same prompt version is never summarized twice.

`tsv` (generated: title + text, English and Arabic configurations, as `email_messages.tsv`)
exists for the eval's comparison with hybrid search over the same sections as chunks
(`evals/pageindex`), not for the lookup itself.

Both tables have forced RLS (migration 0015). A node's document and parent are composite
FKs (same tenant), `ON DELETE CASCADE`: a tree is rebuilt by deleting its nodes.

**`document_uploads`** (P2-11, migration 0032, ADR-044): a PDF a person uploaded from the web
app, from the moment it is stored until it is indexed (`ready`, `document_id` set) or refused
(`failed`, a short `failure_reason`). `title` is the one the person typed (NULL: the PDF's
own title, else the file name, as `index_document` picks it). A ready row stays as the
document's "uploaded by / at" and goes with it (`ON DELETE CASCADE`).
`replaces_document_id`: the document this upload takes the place of once ready (an MSA
always replaces its customer's current one; a policy names it or not); the old one stays in
use until then. Partial unique indexes: one live
(not failed) upload per file, and one upload in flight per customer and per replaced
document, so two uploads can't both replace the same contract.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Computed,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import DocumentKind, DocumentUploadStatus

# The text both configurations index (the same expression in migration 0015).
NODE_TEXT = "coalesce(title, '') || ' ' || coalesce(text, '')"
NODE_TSV = (
    f"to_tsvector('english'::regconfig, {NODE_TEXT})"
    f" || to_tsvector('arabic'::regconfig, {NODE_TEXT})"
)
# `7`, `7.3`, `7.3.1`; `cover`; `p1`, `p2` (the one-node-per-page fallback).
SECTION_NO_PATTERN = r"^(cover|p[1-9][0-9]{0,3}|[1-9][0-9]{0,2}(\.[0-9]{1,3}){0,5})$"


class Document(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "sha256"),
        # An MSA belongs to the tenant's own customer (same tenant: composite FK).
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        Index(None, "tenant_id", "customer_id"),
        CheckConstraint("(kind = 'msa') = (customer_id IS NOT NULL)", name="customer_iff_msa"),
        CheckConstraint("length(title) BETWEEN 1 AND 300", name="title_length"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint(
            "object_key = 'tenants/' || tenant_id::text || '/documents/' || sha256 || '.pdf'",
            name="object_key_in_tenant_prefix",
        ),
        CheckConstraint("page_count BETWEEN 1 AND 2000", name="page_count_range"),
        CheckConstraint("parser_version >= 1", name="parser_version_positive"),
    )

    kind: Mapped[DocumentKind] = mapped_column(db_enum(DocumentKind, "document_kind"))
    customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(Text)
    object_key: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    page_count: Mapped[int] = mapped_column(Integer)
    parser_version: Mapped[int] = mapped_column(Integer)


class DocumentNode(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "document_nodes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "document_id", "section_no"),
        UniqueConstraint("tenant_id", "document_id", "position"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            ["document_nodes.tenant_id", "document_nodes.id"],
            ondelete="CASCADE",
        ),
        Index(None, "tenant_id", "parent_id"),
        # The summary cache: "has this tenant summarized exactly this input with this prompt?"
        Index(None, "tenant_id", "summary_key"),
        Index("ix_document_nodes_tsv", "tsv", postgresql_using="gin"),
        CheckConstraint(f"section_no ~ '{SECTION_NO_PATTERN}'", name="section_no_format"),
        CheckConstraint("length(title) BETWEEN 1 AND 300", name="title_length"),
        CheckConstraint("length(summary) BETWEEN 1 AND 1000", name="summary_length"),
        CheckConstraint("length(text) <= 100000", name="text_length"),
        CheckConstraint("page_start >= 1 AND page_end >= page_start", name="page_range"),
        CheckConstraint("depth BETWEEN 1 AND 6", name="depth_range"),
        CheckConstraint("(depth = 1) = (parent_id IS NULL)", name="parent_iff_nested"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint("summary_key ~ '^[0-9a-f]{64}$'", name="summary_key_format"),
        CheckConstraint("length(summary_prompt) BETWEEN 1 AND 100", name="summary_prompt_length"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    position: Mapped[int] = mapped_column(Integer)
    section_no: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    summary_key: Mapped[str] = mapped_column(Text)
    summary_prompt: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    page_start: Mapped[int] = mapped_column(Integer)
    page_end: Mapped[int] = mapped_column(Integer)
    depth: Mapped[int] = mapped_column(Integer)
    tsv: Mapped[Any | None] = mapped_column(TSVECTOR, Computed(NODE_TSV, persisted=True))


MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # = bankfiles.ingest.MAX_FILE_BYTES (approved 21 Dec)
IN_FLIGHT = "status IN ('queued', 'indexing')"


class DocumentUpload(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "document_uploads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "replaces_document_id"], ["documents.tenant_id", "documents.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "uploaded_by"], ["users.tenant_id", "users.id"]),
        Index(None, "tenant_id", "customer_id"),
        Index(None, "tenant_id", "document_id"),
        Index(None, "tenant_id", "replaces_document_id"),
        Index(None, "tenant_id", "uploaded_by"),
        # One live upload per file (a failed one may be tried again).
        Index(
            "uq_document_uploads_live_sha256",
            "tenant_id",
            "sha256",
            unique=True,
            postgresql_where=text("status <> 'failed'"),
        ),
        # One upload in flight per customer (its MSA) and per document being replaced.
        Index(
            "uq_document_uploads_customer_in_flight",
            "tenant_id",
            "customer_id",
            unique=True,
            postgresql_where=text(IN_FLIGHT),
        ),
        Index(
            "uq_document_uploads_replacing_in_flight",
            "tenant_id",
            "replaces_document_id",
            unique=True,
            postgresql_where=text(IN_FLIGHT),
        ),
        CheckConstraint("(kind = 'msa') = (customer_id IS NOT NULL)", name="customer_iff_msa"),
        CheckConstraint("length(title) BETWEEN 1 AND 300", name="title_length"),
        CheckConstraint("length(file_name) BETWEEN 1 AND 200", name="file_name_length"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint(f"size_bytes BETWEEN 1 AND {MAX_UPLOAD_BYTES}", name="size_range"),
        CheckConstraint("page_count BETWEEN 1 AND 2000", name="page_count_range"),
        CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)", name="reason_iff_failed"
        ),
        CheckConstraint("length(failure_reason) BETWEEN 1 AND 500", name="reason_length"),
        CheckConstraint(
            "(status = 'ready') = (document_id IS NOT NULL)", name="document_iff_ready"
        ),
    )

    kind: Mapped[DocumentKind] = mapped_column(db_enum(DocumentKind, "document_kind"))
    customer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(Text)  # typed by the person; NULL = the PDF's own
    file_name: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    page_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[DocumentUploadStatus] = mapped_column(
        db_enum(DocumentUploadStatus, "document_upload_status")
    )
    failure_reason: Mapped[str | None] = mapped_column(Text)
    replaces_document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    uploaded_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
