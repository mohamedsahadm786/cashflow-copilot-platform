"""Provider webhooks (docs/BLUEPRINT.md section 11.2; phase 3.1a: Gmail).

    POST /webhooks/gmail      Pub/Sub push: "mailbox X moved to historyId N"   → 202

Called by Google, not by a user: no access token, no tenant in the request. In order:
1. **Configured?** `GMAIL_PUSH_AUDIENCE` and `GMAIL_PUSH_SERVICE_ACCOUNT` set, else 404 (the
   route doesn't exist for this deployment).
2. **Who sent it:** the Google OIDC token in `Authorization: Bearer` (`cashflow.mail.push`).
   Missing or failing → 401, before the body is even read.
3. **What it says:** the Pub/Sub envelope → mailbox, historyId, messageId. Malformed → 400.
4. **Whose mailbox:** the pre-tenant lookup `mail_find_connection` (migration 0011). Unknown
   (or claimed by two tenants) → **202** and a warning: an error status would only make
   Pub/Sub retry a push that can never succeed.
5. **Once:** in the tenant's transaction, insert `webhook_receipts (gmail, messageId)`. A
   duplicate → 202, nothing else. New → signal the mailbox's `MailboxSync` **inside** that
   transaction: if the signal fails, the receipt rolls back and the 503 makes Pub/Sub
   deliver it again; if the commit fails after the signal, the retry signals again, which
   is harmless (the sync reads the cursor, not the push).

It answers fast (two small queries and one signal): the fetching happens in the workflows.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.dialects.postgresql import insert

from cashflow.api.problems import ProblemError
from cashflow.config import Settings, WorkflowsBackend
from cashflow.db.enums import MailProvider
from cashflow.db.models.integrations import WebhookReceipt
from cashflow.mail.push import (
    MAX_PUSH_BODY_BYTES,
    PushAuthError,
    PushFormatError,
    PushVerifier,
    parse_push,
)
from cashflow.observability import tracing
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import find_mail_connection
from cashflow.workflows.runner import (
    LoggedMailSyncStarter,
    MailSyncStarter,
    TemporalMailSyncStarter,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


class PushAck(BaseModel):
    status: Literal["accepted", "duplicate", "ignored"]


def gmail_push_configured(settings: Settings) -> bool:
    return bool(settings.gmail_push_audience and settings.gmail_push_service_account)


def _ack(status: Literal["accepted", "duplicate", "ignored"]) -> JSONResponse:
    return JSONResponse(PushAck(status=status).model_dump(), status_code=202)


def _unauthenticated() -> ProblemError:
    return ProblemError(
        "unauthenticated",
        "Authentication required",
        401,
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )


async def _starter(request: Request) -> MailSyncStarter:
    """Temporal (signal-with-start) or, with the inline backend, a log line. The Temporal
    client is made on first use and kept for the life of the app (as in `api/cash.py`)."""
    starter: MailSyncStarter | None = getattr(request.app.state, "mail_sync_starter", None)
    if starter is not None:
        return starter
    settings: Settings = request.app.state.settings
    if settings.workflows_backend is not WorkflowsBackend.TEMPORAL:
        starter = LoggedMailSyncStarter()
    else:
        from temporalio.client import Client  # only the temporal backend needs it

        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        starter = TemporalMailSyncStarter(client)
    request.app.state.mail_sync_starter = starter
    return starter


@router.post(
    "/gmail",
    status_code=202,
    response_model=PushAck,
    summary="Gmail push notification (Pub/Sub push, Google-signed OIDC token)",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def gmail_push(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    verifier: PushVerifier | None = getattr(request.app.state, "push_verifier", None)
    if not gmail_push_configured(settings) or verifier is None:
        raise ProblemError("not-found", "Not Found", 404)

    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthenticated()
    try:
        await verifier.verify(token.strip())
    except PushAuthError as exc:
        log.warning("gmail push refused", extra={"why": str(exc)})
        raise _unauthenticated() from None

    body = await request.body()
    if len(body) > MAX_PUSH_BODY_BYTES:
        raise ProblemError("bad-push", "Not a Gmail push notification", 400)
    try:
        push = parse_push(body)
    except PushFormatError:
        raise ProblemError("bad-push", "Not a Gmail push notification", 400) from None

    sessions = request.app.state.sessionmaker
    found = await find_mail_connection(sessions, MailProvider.GMAIL.value, push.email_address)
    if found is None:
        # The address is in our logs only as a domain: it is someone's mailbox.
        log.warning(
            "gmail push for an unknown mailbox",
            extra={"domain": push.email_address.rsplit("@", 1)[-1]},
        )
        return _ack("ignored")

    starter = await _starter(request)
    async with tenant_transaction(sessions, found.tenant_id) as s:
        new = (
            await s.execute(
                insert(WebhookReceipt)
                .values(
                    tenant_id=found.tenant_id,
                    provider=MailProvider.GMAIL,
                    notification_id=push.notification_id,
                )
                .on_conflict_do_nothing()
                .returning(WebhookReceipt.notification_id)
            )
        ).scalar_one_or_none()
        if new is None:
            return _ack("duplicate")
        try:
            await starter.changed(found.tenant_id, found.connection_id, push.history_id)
        except Exception as exc:  # Temporal down: undo the receipt, let Pub/Sub retry
            log.warning("mailbox sync not signalled", extra={"why": type(exc).__name__})
            raise ProblemError(
                "unavailable",
                "Try again later",
                503,
                headers={"Retry-After": "10"},
            ) from None
    return _ack("accepted")
