"""The e-invoice webhook (phase 4.3, ADR-029; BLUEPRINT 11.2).

    POST /webhooks/einvoice/{connection_id}   the ASP's MLS status   → 200

Called by the tenant's ASP, not by a user: no access token. In order:
1. **Size:** more than 512 KB → **413**, before the body is read in full.
2. **Whose:** the URL's connection id → `einvoice_find_connection` (migration 0023: an
   active `asp` connection of an active tenant). Unknown → **401**, the same answer as a
   bad signature (no oracle). **The tenant never comes from the body.**
3. **Who sent it:** Standard Webhooks headers (`webhook-id`, `webhook-timestamp`,
   `webhook-signature`): HMAC-SHA256 under one of the connection's 1-2 secrets (rotation),
   constant-time compare, timestamp within **5 minutes of our clock** (injected in tests as
   `app.state.now`). Bad → **401** with no detail, audited `einvoice.webhook_refused`
   (sizes only, never the body).
4. **What it says:** JSON `{type: "einvoice.mls", timestamp, data: {document_id, mls_xml}}`;
   the MLS read with defusedxml (`einvoice.mls`). Unusable → **400**, audited (sizes only).
5. **Once:** in the tenant's transaction, insert the receipt `(tenant, webhook-id)`. A repeat
   → **200 `duplicate`**, nothing else (its `replays` counted, audited). New → `apply_mls`
   in the same transaction (the status, the event row, the task, the audit, the outbox).
   A document we don't know (yet) → **404**: the receipt rolls back, the ASP retries later.
   An MLS about another document than `document_id` → **400**.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from cashflow.api.problems import ProblemError
from cashflow.audit import log as audit
from cashflow.config import Settings
from cashflow.connectors.base import PermanentConnectorError
from cashflow.db.enums import ActorType
from cashflow.db.models.einvoice import EInvoiceWebhookReceipt
from cashflow.db.models.integrations import Connection
from cashflow.einvoice import service as einvoice
from cashflow.einvoice import signing
from cashflow.einvoice.mls import MlsRefused, parse_mls
from cashflow.einvoice.mock_asp import EVENT_TYPE
from cashflow.einvoice.provider import webhook_secrets
from cashflow.security.envelope import kms_from_settings
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import find_asp_connection

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])

MAX_EINVOICE_BODY_BYTES = 512 * 1024  # an MLS (≤ 256 KB) JSON-escaped, with room to spare


class EInvoiceWebhookAck(BaseModel):
    status: Literal["accepted", "duplicate"]
    # What the MLS did (accepted only): applied | stale | repeat | conflict.
    verdict: str | None = None


def _unauthenticated() -> ProblemError:
    return ProblemError("unauthenticated", "Authentication required", 401)


async def _capped_body(request: Request, limit: int) -> bytes | None:
    """The raw body, or None as soon as it is bigger than `limit` (never read in full)."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > limit):
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _now(request: Request) -> float:
    """Our clock (tests inject `app.state.now`); never the sender's."""
    clock = getattr(request.app.state, "now", None)
    return float(clock()) if callable(clock) else time.time()


def parse_payload(body: bytes) -> tuple[str, bytes]:
    """(document_id, the MLS XML) from `{type, timestamp, data: {document_id, mls_xml}}`."""
    data: Any = json.loads(body)
    if not isinstance(data, dict) or data.get("type") != EVENT_TYPE:
        raise ValueError("not an e-invoice MLS webhook")
    inner = data.get("data")
    if not isinstance(inner, dict):
        raise ValueError("no data")
    document_id, mls_xml = inner.get("document_id"), inner.get("mls_xml")
    if not isinstance(document_id, str) or not 1 <= len(document_id) <= 200:
        raise ValueError("bad document_id")
    if not isinstance(mls_xml, str):
        raise ValueError("bad mls_xml")
    return document_id, mls_xml.encode("utf-8")


async def _audit(
    request: Request, tenant_id: uuid.UUID, connection_id: uuid.UUID, action: str, **details: Any
) -> None:
    async with tenant_transaction(request.app.state.sessionmaker, tenant_id) as s:
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action=action,
            subject_type="connection",
            subject_id=connection_id,
            details=details,
        )


@router.post(
    "/einvoice/{connection_id}",
    response_model=EInvoiceWebhookAck,
    summary="E-invoice status from the ASP (Peppol MLS; Standard Webhooks signature)",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def einvoice_webhook(connection_id: uuid.UUID, request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    sessions = request.app.state.sessionmaker
    body = await _capped_body(request, MAX_EINVOICE_BODY_BYTES)
    if body is None:
        raise ProblemError("too-large", "Payload Too Large", 413)
    found = await find_asp_connection(sessions, connection_id)
    if found is None:
        log.warning("e-invoice webhook for an unknown connection")
        raise _unauthenticated()
    tenant_id = found.tenant_id

    # 3. the signature, with the connection's secrets (opened in memory only)
    async with tenant_transaction(sessions, tenant_id) as s:
        connection = await s.get(Connection, found.connection_id)
    try:
        if connection is None:
            raise PermanentConnectorError("connection gone")
        secrets = webhook_secrets(kms_from_settings(settings), connection)
        verified = signing.verify(secrets, request.headers, body, now=_now(request))
    except (signing.SignatureError, PermanentConnectorError):
        await _audit(
            request,
            tenant_id,
            found.connection_id,
            "einvoice.webhook_refused",
            bytes=len(body),
            check="signature",
        )
        raise _unauthenticated() from None

    # 4. the payload
    try:
        document_id, mls_xml = parse_payload(body)
        mls = parse_mls(mls_xml)
    except (ValueError, MlsRefused) as exc:  # json.JSONDecodeError is a ValueError
        await _audit(
            request,
            tenant_id,
            found.connection_id,
            "einvoice.webhook_unusable",
            bytes=len(body),
            why=type(exc).__name__,
        )
        raise ProblemError("bad-webhook", "Not a usable e-invoice status", 400) from None

    # 5. once, then the effects, in one transaction
    try:
        async with tenant_transaction(sessions, tenant_id) as s:
            new = (
                await s.execute(
                    insert(EInvoiceWebhookReceipt)
                    .values(
                        tenant_id=tenant_id,
                        webhook_id=verified.msg_id,
                        connection_id=found.connection_id,
                        body_sha256=hashlib.sha256(body).hexdigest(),
                    )
                    .on_conflict_do_nothing()
                    .returning(EInvoiceWebhookReceipt.webhook_id)
                )
            ).scalar_one_or_none()
            if new is None:
                await s.execute(
                    update(EInvoiceWebhookReceipt)
                    .where(EInvoiceWebhookReceipt.webhook_id == verified.msg_id)
                    .values(
                        replays=EInvoiceWebhookReceipt.replays + 1,
                        last_replay_at=dt.datetime.fromtimestamp(_now(request), dt.UTC),
                    )
                )
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.SYSTEM,
                    actor_id=None,
                    action="einvoice.webhook_replayed",
                    subject_type="connection",
                    subject_id=found.connection_id,
                    details={"webhook_id": verified.msg_id, "bytes": len(body)},
                )
                return JSONResponse(EInvoiceWebhookAck(status="duplicate").model_dump())
            applied = await einvoice.apply_mls(
                s,
                tenant_id,
                connection_id=found.connection_id,
                document_id=document_id,
                webhook_id=verified.msg_id,
                mls=mls,
                now=dt.datetime.fromtimestamp(_now(request), dt.UTC),
            )
    except einvoice.UnknownDocument:
        log.warning("e-invoice webhook for an unknown document")
        raise ProblemError("not-found", "Unknown document", 404) from None
    except einvoice.DocumentMismatch:
        raise ProblemError("bad-webhook", "Not a usable e-invoice status", 400) from None
    return JSONResponse(
        EInvoiceWebhookAck(status="accepted", verdict=applied.verdict.value).model_dump()
    )
