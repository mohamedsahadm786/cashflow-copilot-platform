"""The platform audit log (6.6c): what happened outside every tenant.

One row per event, append-only (migration 0030: no UPDATE / DELETE grant and a trigger).
Details never hold a secret, a token or a password; e-mail addresses appear only for our
own staff, never a tenant's people (their invitations are audited in the tenant's log).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.db.models.platform import PlatformAuditLog


async def platform_audit(
    s: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    action: str,
    subject_type: str,
    subject_id: str | uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    s.add(
        PlatformAuditLog(
            actor_id=actor_id,
            action=action,
            subject_type=subject_type,
            subject_id=None if subject_id is None else str(subject_id),
            details=details or {},
        )
    )
    await s.flush()
