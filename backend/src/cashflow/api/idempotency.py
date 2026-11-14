"""Idempotency-Key: a retried click never acts twice (docs/BLUEPRINT.md section 11.3).

The web app makes one random key per user action. If the network drops after we approved
but before the browser heard back, the retry carries the same key and gets the **stored**
answer instead of a second approval.

    found, same request    -> the stored response (header `Idempotent-Replayed: true`)
    found, other request   -> 422 (a key is for one action only)
    not found              -> do the work, store the response in the same transaction

Two requests with the same key at the same moment: a transaction-level advisory lock on
(tenant, user, key) makes the second wait until the first commits, and then it finds the
stored response. Without it, the second would see the item already approved and answer 409.
Only successes are stored: a refused request changed nothing, so retrying it is safe.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api.problems import ProblemError
from cashflow.db.models.access import IdempotencyKey

MAX_KEY_LENGTH = 255


@dataclass(frozen=True, slots=True)
class Stored:
    status: int
    body: dict[str, Any]


def check_key(key: str | None) -> str:
    if key is None or not key.strip():
        raise ProblemError(
            "idempotency-key-required",
            "Idempotency-Key header required",
            400,
            detail="Send a new random key per action and reuse it when retrying.",
        )
    if len(key) > MAX_KEY_LENGTH:
        raise ProblemError("idempotency-key-invalid", "Idempotency-Key is too long", 400)
    return key


def request_hash(method: str, path: str, body: Any) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{method} {path}\n{canonical}".encode()).hexdigest()


async def lookup(s: AsyncSession, user_id: uuid.UUID, key: str, req_hash: str) -> Stored | None:
    # Waits for any other transaction holding the same (tenant, user, key). The tenant is
    # already fixed by the transaction (RLS); it is part of the lock name anyway.
    await s.execute(
        text(
            "SELECT pg_advisory_xact_lock(hashtextextended("
            "current_setting('app.tenant_id') || ':' || :u || ':' || :k, 0))"
        ),
        {"u": str(user_id), "k": key},
    )
    # An expired key is as good as new.
    await s.execute(
        delete(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.key == key,
            IdempotencyKey.expires_at <= func.now(),
        )
    )
    row = (
        await s.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id, IdempotencyKey.key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.request_hash != req_hash:
        raise ProblemError(
            "idempotency-key-reused",
            "This Idempotency-Key was used for a different request",
            422,
        )
    return Stored(status=row.response_status, body=row.response_body)


async def store(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    key: str,
    req_hash: str,
    status: int,
    body: dict[str, Any],
) -> None:
    s.add(
        IdempotencyKey(
            tenant_id=tenant_id,
            user_id=user_id,
            key=key,
            request_hash=req_hash,
            response_status=status,
            response_body=body,
        )
    )
    await s.flush()
