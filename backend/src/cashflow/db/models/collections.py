"""Collections (dunning) for overdue invoices (phase 4.1; BLUEPRINT 5.5, 6, 9.4).

**`collection_cases`**: one per invoice, ever (`UNIQUE (tenant, invoice)`): a case a person
stopped stays stopped, and the daily scan never opens a second one. Its `CollectionCase`
workflow (`{tenant}:collection:{invoice}`) moves it; every move is audited with its reason
(`subject_type = 'collection_case'`).
- `step`: the last reminder step **handled** (sent, rejected or skipped): 0 pre-due,
  1 friendly, 2 firm, 3 final notice, 4 the +45-day call task. NULL = nothing yet.
- `status` / `paused_reason` / `outcome`: see `CollectionStatus`, `CollectionPause`,
  `CollectionOutcome`. Paused ⇔ a reason; closed or stopped ⇔ an outcome.
- `next_action_on`: the UAE date the case looks again (the next step's date, or the end of
  a promise to pay); NULL while paused without an end, waiting for a person, or finished.
- `evaluated_on`: the UAE date the case was last evaluated (the scan's "today"); the case
  page shows its days overdue as of that date (Demo 4 finding 6).
- `promised_until` / `promise_email_id`: a promise to pay from an allowlisted contact of
  this customer: the **last day of its pause** (the promised date + 3 days when the date is
  written in the email; 7 days from the email otherwise).

**`collection_drafts`**: one reminder draft per case step (a withdrawn one doesn't count:
a case that paused may draft the same step again later). What was drafted and how: by the
model (`source = model`, `prompt`, `model`) or the reviewed template (`source = template`,
`fallback_reason` says why: a failed code check or a model error). `checks` lists the code
checks that failed on the model's draft (empty when it passed). The email itself, its
edits, approval and send live on the linked `outbound_messages` row (`message_id`), which
goes through the same approvals engine and guarded send as a dispute reply (3.7).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import Base, CreatedAt, TenantFk, UpdatedAt, UuidPk, db_enum
from cashflow.db.enums import (
    CollectionDraftStatus,
    CollectionOutcome,
    CollectionPause,
    CollectionStatus,
    ReplyLanguage,
)


class CollectionCase(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "collection_cases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "invoice_id"),  # one case per invoice, ever
        ForeignKeyConstraint(["tenant_id", "invoice_id"], ["invoices.tenant_id", "invoices.id"]),
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "promise_email_id"], ["email_messages.tenant_id", "email_messages.id"]
        ),
        ForeignKeyConstraint(["tenant_id", "stopped_by"], ["users.tenant_id", "users.id"]),
        Index(None, "tenant_id", "customer_id"),
        Index(None, "tenant_id", "status"),
        Index(None, "tenant_id", "promise_email_id"),
        Index(None, "tenant_id", "stopped_by"),
        CheckConstraint("step IS NULL OR step BETWEEN 0 AND 4", name="step_range"),
        CheckConstraint(
            "(status = 'paused') = (paused_reason IS NOT NULL)", name="paused_iff_reason"
        ),
        CheckConstraint(
            "(status IN ('closed', 'stopped')) = (outcome IS NOT NULL)", name="ended_iff_outcome"
        ),
        CheckConstraint(
            "outcome IS DISTINCT FROM 'stopped_by_person' OR stopped_by IS NOT NULL",
            name="person_stop_has_who",
        ),
        CheckConstraint(
            "(promised_until IS NULL) = (promise_email_id IS NULL)", name="promise_has_email"
        ),
        CheckConstraint("length(workflow_id) BETWEEN 1 AND 200", name="workflow_id_length"),
    )

    invoice_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    customer_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[CollectionStatus] = mapped_column(
        db_enum(CollectionStatus, "collection_status"),
        server_default=CollectionStatus.ACTIVE.value,
    )
    step: Mapped[int | None] = mapped_column(SmallInteger)
    paused_reason: Mapped[CollectionPause | None] = mapped_column(
        db_enum(CollectionPause, "paused_reason")
    )
    next_action_on: Mapped[dt.date | None] = mapped_column(Date)
    last_sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[CollectionOutcome | None] = mapped_column(
        db_enum(CollectionOutcome, "collection_outcome")
    )
    workflow_id: Mapped[str] = mapped_column(Text)
    promised_until: Mapped[dt.date | None] = mapped_column(Date)
    promise_email_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    stopped_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ended_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    # Demo 4 finding 6 (0025): the UAE date of the last evaluation (the scan's "today").
    evaluated_on: Mapped[dt.date | None] = mapped_column(Date)


class CollectionDraft(UuidPk, TenantFk, CreatedAt, UpdatedAt, Base):
    __tablename__ = "collection_drafts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "message_id"),
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["collection_cases.tenant_id", "collection_cases.id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "message_id"], ["outbound_messages.tenant_id", "outbound_messages.id"]
        ),
        # One live draft per case step: a retried draft activity writes nothing new.
        Index(
            "uq_collection_drafts_live_step",
            "tenant_id",
            "case_id",
            "step",
            unique=True,
            postgresql_where=text("status <> 'withdrawn'"),
        ),
        Index(None, "tenant_id", "case_id"),
        CheckConstraint("step BETWEEN 0 AND 3", name="step_range"),
        CheckConstraint("source IN ('model', 'template')", name="source_kind"),
        CheckConstraint(
            "(source = 'template') = (fallback_reason IS NOT NULL)", name="template_iff_reason"
        ),
        CheckConstraint("length(body) BETWEEN 1 AND 20000", name="body_length"),
        CheckConstraint("tone IN ('friendly', 'firm', 'final')", name="tone_kind"),
    )

    case_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    step: Mapped[int] = mapped_column(SmallInteger)
    tone: Mapped[str] = mapped_column(Text)
    language: Mapped[ReplyLanguage] = mapped_column(db_enum(ReplyLanguage, "draft_language"))
    body: Mapped[str] = mapped_column(Text)  # as drafted (a person's edit is on the message)
    source: Mapped[str] = mapped_column(Text)  # model | template
    prompt: Mapped[str | None] = mapped_column(Text)  # collection_reminder@v2 (v1 before 4.2)
    model: Mapped[str | None] = mapped_column(Text)
    fallback_reason: Mapped[str | None] = mapped_column(Text)
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'"))
    status: Mapped[CollectionDraftStatus] = mapped_column(
        db_enum(CollectionDraftStatus, "draft_status"),
        server_default=CollectionDraftStatus.PENDING.value,
    )
