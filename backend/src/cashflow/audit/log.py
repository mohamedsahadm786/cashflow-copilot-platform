"""The hash-chained audit log (docs/BLUEPRINT.md sections 5.7 and 19).

Every row stores `hash = sha256(prev_hash + canonical_json(content))`, where `prev_hash` is
the previous row's hash **in the same tenant** (the first row's is 64 zeros). Changing any
old row changes its hash, so the next row no longer points at it: `verify_chain` names the
first row where the chain breaks.

Three layers, each against a different person:
- the app role has INSERT + SELECT only (it can't edit or delete);
- a trigger refuses UPDATE/DELETE/TRUNCATE for everyone, the table owner included;
- the chain shows any edit that got past both (e.g. an owner who disabled the trigger).

What the chain alone can't show: someone who rewrites **every** row after the one they
changed, or cuts rows off the end. That needs a copy of the latest hash kept somewhere they
can't write (the S3 audit archive, a later phase).

`append` takes a transaction-level advisory lock per tenant, so two writers can't both read
the same "latest hash" and fork the chain (`UNIQUE(tenant_id, prev_hash)` would refuse the
second anyway). Call it inside the same transaction as the change it records.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.enums import ActorType
from cashflow.db.models.ledger import AuditLog

GENESIS = "0" * 64
_BATCH = 1000


def canonical_json(value: Any) -> str:
    """One exact text for one value: sorted keys, no spaces, UTF-8 kept as is (Arabic
    names stay readable). Values must be JSON types; amounts go in as strings ("78500.00")
    so no float rounding can change a hash."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _content(
    tenant_id: uuid.UUID,
    occurred_at: dt.datetime,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    action: str,
    subject_type: str,
    subject_id: uuid.UUID | None,
    details: dict[str, Any],
) -> dict[str, Any]:
    return {
        "tenant_id": str(tenant_id),
        # UTC, microseconds: exactly what Postgres timestamptz stores and gives back.
        "occurred_at": occurred_at.astimezone(dt.UTC).isoformat(timespec="microseconds"),
        "actor_type": actor_type.value,
        "actor_id": None if actor_id is None else str(actor_id),
        "action": action,
        "subject_type": subject_type,
        "subject_id": None if subject_id is None else str(subject_id),
        "details": details,
    }


def chain_hash(prev_hash: str, content: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical_json(content)).encode()).hexdigest()


def row_hash(row: AuditLog) -> str:
    """Recompute a stored row's hash from its own columns."""
    return chain_hash(
        row.prev_hash,
        _content(
            row.tenant_id,
            row.occurred_at,
            row.actor_type,
            row.actor_id,
            row.action,
            row.subject_type,
            row.subject_id,
            row.details,
        ),
    )


async def append(
    s: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_type: ActorType,
    actor_id: uuid.UUID | None,
    action: str,
    subject_type: str,
    subject_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Add one row at the end of the tenant's chain (inside the caller's transaction)."""
    # One writer per tenant at a time, until this transaction ends.
    await s.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('audit:' || :t, 0))"),
        {"t": str(tenant_id)},
    )
    prev_hash = (
        await s.execute(
            select(AuditLog.hash)
            .where(AuditLog.tenant_id == tenant_id)
            .order_by(AuditLog.seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none() or GENESIS
    # Truncated to microseconds, as Postgres stores it, so the hash can be recomputed.
    occurred_at = dt.datetime.now(dt.UTC)
    details = details or {}
    content = _content(
        tenant_id, occurred_at, actor_type, actor_id, action, subject_type, subject_id, details
    )
    row = AuditLog(
        tenant_id=tenant_id,
        occurred_at=occurred_at,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        details=details,
        prev_hash=prev_hash,
        hash=chain_hash(prev_hash, content),
    )
    s.add(row)
    await s.flush()
    return row


@dataclass(frozen=True, slots=True)
class ChainReport:
    ok: bool
    rows_checked: int
    broken_at_seq: int | None = None
    reason: str | None = None
    head_hash: str = GENESIS  # the latest hash: what an external anchor would keep

    def as_json(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "rows_checked": self.rows_checked,
            "broken_at_seq": self.broken_at_seq,
            "reason": self.reason,
            "head_hash": self.head_hash,
        }


async def verify_chain(s: AsyncSession, tenant_id: uuid.UUID) -> ChainReport:
    """Walk the tenant's rows in order and recompute every link. Reads in batches."""
    expected_prev, checked, last_seq = GENESIS, 0, 0
    while True:
        rows = (
            (
                await s.execute(
                    select(AuditLog)
                    .where(AuditLog.tenant_id == tenant_id, AuditLog.seq > last_seq)
                    .order_by(AuditLog.seq)
                    .limit(_BATCH)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return ChainReport(ok=True, rows_checked=checked, head_hash=expected_prev)
        for row in rows:
            if row.prev_hash != expected_prev:
                return ChainReport(
                    False,
                    checked,
                    row.seq,
                    "prev_hash does not match the row before it (a row was removed, added "
                    "or rewritten before this one)",
                    expected_prev,
                )
            if row_hash(row) != row.hash:
                return ChainReport(
                    False, checked, row.seq, "the row's content was changed", expected_prev
                )
            expected_prev, checked, last_seq = row.hash, checked + 1, row.seq
