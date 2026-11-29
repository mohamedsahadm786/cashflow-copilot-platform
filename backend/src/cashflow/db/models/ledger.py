"""Approvals, the audit log and the event tables (docs/BLUEPRINT.md section 5.7)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cashflow.db.base import (
    Base,
    CreatedAt,
    Money,
    TenantFk,
    Timestamp,
    UuidPk,
    db_enum,
)
from cashflow.db.enums import (
    ActionType,
    ActorType,
    ApprovalSubject,
    Decision,
    DeliveryStatus,
    Role,
)

SHA256_HEX = "'^[0-9a-f]{64}$'"


class Approval(UuidPk, TenantFk, CreatedAt, Base):
    """One person's decision on one item (section 7).

    `subject_id` points at a different table depending on `subject_type`, so it can't have
    a foreign key (a "polymorphic reference"). The approval service checks it exists.
    """

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # One decision per person per item: maker-checker needs two different people.
        UniqueConstraint("tenant_id", "subject_type", "subject_id", "user_id"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="RESTRICT"
        ),
        Index(None, "tenant_id", "user_id"),
        CheckConstraint("step IN (1, 2)", name="step_one_or_two"),
        CheckConstraint("amount IS NULL OR amount > 0", name="amount_positive"),
    )

    subject_type: Mapped[ApprovalSubject] = mapped_column(
        db_enum(ApprovalSubject, "approval_subject_type")
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    action_type: Mapped[ActionType] = mapped_column(db_enum(ActionType, "approval_action_type"))
    amount: Mapped[Money | None]
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # The role at the time of the decision: a later role change doesn't rewrite history.
    role: Mapped[Role] = mapped_column(db_enum(Role, "approval_role"))
    decision: Mapped[Decision] = mapped_column(db_enum(Decision, "decision"))
    step: Mapped[int] = mapped_column(Integer)
    is_final: Mapped[bool] = mapped_column(Boolean)
    comment: Mapped[str | None] = mapped_column(Text)


class AuditLog(TenantFk, Base):
    """Append-only, hash-chained per tenant (section 5.7; written in phase 1.5).

    Each row's `hash` covers its content and `prev_hash`, so editing any row breaks the
    chain from there on. UPDATE/DELETE are blocked by a trigger and by grants (phase 1.5).
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        Index(None, "tenant_id", "seq"),  # verify_chain walks a tenant's rows in order
        # 3.9 (0020): "the latest audit row of these subjects" (why an email needs a person).
        Index(None, "tenant_id", "subject_id"),
        # No fork: two rows can't both claim the same predecessor.
        UniqueConstraint("tenant_id", "prev_hash"),
        CheckConstraint(f"hash ~ {SHA256_HEX}", name="hash_format"),
        CheckConstraint(f"prev_hash ~ {SHA256_HEX}", name="prev_hash_format"),
    )

    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    occurred_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    actor_type: Mapped[ActorType] = mapped_column(db_enum(ActorType, "actor_type"))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # NULL for system
    action: Mapped[str] = mapped_column(Text)  # e.g. payment_proposal.approved
    subject_type: Mapped[str] = mapped_column(Text)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    prev_hash: Mapped[str] = mapped_column(Text)  # the first row of a tenant: 64 zeros
    hash: Mapped[str] = mapped_column(Text)


class Outbox(TenantFk, Base):
    """Events written in the same transaction as the change they describe (ADR-006).

    `id` is the event_id. The poller (or Debezium) publishes rows and sets dispatched_at.
    """

    __tablename__ = "outbox"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        # The poller's query: the oldest undispatched events. A partial index holds only
        # those rows, so it stays tiny however big the table grows.
        Index(
            "ix_outbox_undispatched",
            "occurred_at",
            postgresql_where=text("dispatched_at IS NULL"),
        ),
        CheckConstraint("schema_version >= 1", name="schema_version_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("uuidv7()")
    )
    event_type: Mapped[str] = mapped_column(Text)  # e.g. payment.applied (section 10.2)
    aggregate_type: Mapped[str] = mapped_column(Text)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    partition_key: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    schema_version: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    occurred_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    dispatched_at: Mapped[Timestamp | None]


class EventDelivery(TenantFk, Base):
    """Postgres mode only (`EVENTS_BACKEND=postgres`, BLUEPRINT 10.3): one row per consumer
    per event, written by the outbox poller. A consumer claims its `pending` rows; each claim
    counts as an attempt and leases the row until `next_attempt_at`, so a consumer that dies
    mid-way loses nothing (the lease runs out and the row is claimed again). After 3 failed
    attempts the row is `dead`. With Kafka, consumer groups and the DLQ do this instead."""

    __tablename__ = "event_deliveries"
    __table_args__ = (
        PrimaryKeyConstraint("consumer", "event_id"),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"], ["outbox.tenant_id", "outbox.id"], ondelete="CASCADE"
        ),
        Index(None, "tenant_id", "event_id"),
        # A consumer's query: its pending rows that are due. Partial: done rows drop out.
        Index(
            "ix_event_deliveries_due",
            "consumer",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
    )

    consumer: Mapped[str] = mapped_column(Text)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[DeliveryStatus] = mapped_column(
        db_enum(DeliveryStatus, "delivery_status"), server_default=DeliveryStatus.PENDING.value
    )
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_attempt_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
    done_at: Mapped[Timestamp | None]


class Inbox(TenantFk, Base):
    """One row per (consumer, event) already handled: a duplicate delivery is skipped."""

    __tablename__ = "inbox"
    __table_args__ = (
        PrimaryKeyConstraint("consumer", "event_id"),
        Index(None, "tenant_id"),
    )

    consumer: Mapped[str] = mapped_column(Text)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    processed_at: Mapped[Timestamp] = mapped_column(server_default=text("now()"))
