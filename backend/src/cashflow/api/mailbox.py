"""Connect the tenant's Gmail mailbox from the app (6.6 amendment of ADR-042; BLUEPRINT 15).

    GET  /api/v1/connections/gmail            tenant_admin: the mailboxes + whether connecting
                                              is possible here (our Google client configured)
    POST /api/v1/connections/gmail/start      tenant_admin: {mailbox, topic?} -> {authorization_url}
                                              and a sealed 10-minute cookie
    GET  /api/v1/connections/gmail/callback   Google's redirect (a browser navigation): the
                                              same checks as `make gmail-connect`, then 303
                                              to /settings?gmail=<result>

Why: in the cloud there is no laptop listener on 127.0.0.1 for Google to redirect to (the
RFC 8252 loopback flow of `make gmail-connect`), and the operator has no kubectl. A "Web
application" OAuth client redirects to `<PUBLIC_WEB_URL>/api/v1/connections/gmail/callback`
(registered once per public host at Google), and steps 2-5 of
`cashflow.connectors.mail.gmail_connect` run here, unchanged:

1. `start` (an authenticated tenant admin) makes `state` + a PKCE verifier and seals them with
   the tenant, the user, the mailbox and the topic into an HttpOnly, Secure, SameSite=Lax
   cookie on this path only (AES-256-GCM, SSO_FLOW_KEY, its own AAD, 10 minutes): no
   server-side session, nothing the browser can read or change.
2. `callback` requires that cookie and an equal `state` (CSRF), exchanges the code with the
   verifier, accepts only gmail.readonly (+ gmail.send), checks the signed-in Google account IS
   the mailbox, starts the watch, and stores the connection in one transaction (the refresh
   token sealed with the KMS key; audit `connection.connected` by that user). Then the tenant's
   schedules are brought up to date (mail sync, watch renewal); if Temporal can't be reached
   the result says so and the next seed / `make schedules` run makes them.
3. Every failure goes back to the settings page with one short code; the detail goes to the
   log, never to the browser. No token ever travels in a URL or a log line.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Cookie, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.client import Client

from cashflow.api.auth import NO_STORE
from cashflow.api.deps import Principal, TenantSession, anonymous_rate_limit, require
from cashflow.api.problems import ProblemError
from cashflow.auth.oidc import random_value
from cashflow.auth.permissions import Permission
from cashflow.auth.sso_flow import FlowError, load_key, seal, unseal
from cashflow.config import Settings
from cashflow.connectors.mail.gmail import GMAIL_API, GMAIL_SEND, GmailApp, gmail_app_from_settings
from cashflow.connectors.mail.gmail_connect import (
    ConnectError,
    authorization_url,
    clean_mailbox,
    clean_topic,
    exchange_code,
    save_connection,
    verify_and_watch,
)
from cashflow.db.enums import ConnectionKind
from cashflow.db.models.integrations import Connection
from cashflow.observability import tracing
from cashflow.security.envelope import kms_from_settings
from cashflow.workflows.schedules import ensure_schedules

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/connections/gmail", tags=["connections"])
CALLBACK_PATH = "/api/v1/connections/gmail/callback"
FLOW_COOKIE = "__Secure-gmail-flow"
FLOW_PATH = "/api/v1/connections/gmail"
_AAD = b"cashflow gmail connect v1"  # never unseals an SSO or MCP value, nor they this one
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]


class MailboxRow(BaseModel):
    mailbox: str
    status: str
    real: bool  # False: the demo's fake mailbox (dev only)
    can_send: bool
    last_error: str | None


class MailboxesOut(BaseModel):
    available: bool  # our Google OAuth client + the flow key are configured here
    redirect_uri: str  # what the Google client must list (Authorized redirect URIs)
    default_topic: str | None
    mailboxes: list[MailboxRow]


class StartBody(BaseModel):
    mailbox: str = Field(min_length=3, max_length=320)
    topic: str | None = Field(default=None, max_length=300)


class StartOut(BaseModel):
    authorization_url: str


def redirect_uri(settings: Settings) -> str:
    return settings.public_web_url.rstrip("/") + CALLBACK_PATH


def gmail_app(request: Request) -> GmailApp | None:
    """Our Google client (tests put a fake Google's here)."""
    app: GmailApp | None = getattr(request.app.state, "gmail_app", None)
    return app or gmail_app_from_settings(request.app.state.settings)


@router.get("", response_model=MailboxesOut)
async def list_mailboxes(request: Request, _: Admin, session: TenantSession) -> MailboxesOut:
    settings: Settings = request.app.state.settings
    rows = (
        await session.execute(
            select(Connection)
            .where(Connection.kind == ConnectionKind.GMAIL)
            .order_by(Connection.created_at)
        )
    ).scalars()
    return MailboxesOut(
        available=gmail_app(request) is not None and settings.sso_flow_key is not None,
        redirect_uri=redirect_uri(settings),
        default_topic=settings.gmail_pubsub_topic,
        mailboxes=[
            MailboxRow(
                mailbox=str(c.config.get("mailbox", "")),
                status=c.status.value,
                real=str(c.config.get("url", "")).rstrip("/") == GMAIL_API,
                can_send=GMAIL_SEND in (c.config.get("scopes") or []),
                last_error=c.last_error,
            )
            for c in rows
        ],
    )


@router.post("/start", response_model=StartOut)
async def start(request: Request, body: StartBody, principal: Admin) -> JSONResponse:
    settings: Settings = request.app.state.settings
    app = gmail_app(request)
    if app is None or settings.sso_flow_key is None:
        raise ProblemError(
            "gmail_unavailable",
            "Gmail can't be connected here: GMAIL_OAUTH_CLIENT_ID / _SECRET or SSO_FLOW_KEY unset",
            409,
        )
    topic = (body.topic or settings.gmail_pubsub_topic or "").strip()
    try:
        mailbox, topic = clean_mailbox(body.mailbox), clean_topic(topic)
    except ConnectError as exc:
        raise ProblemError("invalid_mailbox", str(exc), 422) from None
    state, verifier = random_value(), random_value()
    url = authorization_url(app, mailbox, redirect_uri(settings), state, verifier)
    flow = seal(
        load_key(settings.sso_flow_key.get_secret_value()),
        {
            "t": str(principal.tenant_id),
            "u": str(principal.user_id),
            "m": mailbox,
            "topic": topic,
            "s": state,
            "v": verifier,
        },
        aad=_AAD,
    )
    response = JSONResponse(StartOut(authorization_url=url).model_dump())
    response.set_cookie(
        FLOW_COOKIE,
        flow,
        max_age=600,
        path=FLOW_PATH,
        secure=True,
        httponly=True,
        samesite="lax",  # sent on Google's top-level redirect back to us
    )
    response.headers.update(NO_STORE)
    return response


def _back(settings: Settings, result: str, **extra: str) -> RedirectResponse:
    query = urlencode({"gmail": result} | extra)
    response = RedirectResponse(
        f"{settings.public_web_url.rstrip('/')}/settings?{query}", status_code=303
    )
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True)
    response.headers.update(NO_STORE)
    return response


async def update_schedules(settings: Settings, sm: async_sessionmaker[AsyncSession]) -> bool:
    """Every tenant's schedules, as `make schedules` (the new mailbox's sync + renewal)."""
    try:
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            interceptors=tracing.temporal_interceptors(),
        )
        await ensure_schedules(client, sm)
    except Exception as exc:
        log.warning("gmail connected, schedules not updated", extra={"why": type(exc).__name__})
        return False
    return True


@router.get(
    "/callback",
    response_class=RedirectResponse,
    status_code=303,
    dependencies=[Depends(anonymous_rate_limit)],
    responses={303: {"description": "To /settings?gmail=connected (or an error code)"}},
)
async def callback(
    request: Request,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
    flow: Annotated[str | None, Cookie(alias=FLOW_COOKIE)] = None,
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    key, app = settings.sso_flow_key, gmail_app(request)
    if not flow or key is None or app is None:
        return _back(settings, "expired")
    try:
        started = unseal(load_key(key.get_secret_value()), flow, aad=_AAD)
    except FlowError:
        return _back(settings, "expired")
    if error is not None:
        return _back(settings, "cancelled")  # e.g. access_denied: the person said no
    if not state or not code or not secrets.compare_digest(state, str(started["s"])):
        log.warning("gmail callback with a state that isn't ours")
        return _back(settings, "failed")
    tenant_id, user_id = uuid.UUID(started["t"]), uuid.UUID(started["u"])
    mailbox, topic = str(started["m"]), str(started["topic"])
    try:
        grant = await exchange_code(app, code, redirect_uri(settings), str(started["v"]))
        sub = await verify_and_watch(app, mailbox, topic, grant)
    except ConnectError as exc:
        log.warning("gmail connect refused", extra={"why": str(exc)})
        return _back(settings, "refused", reason=_short(str(exc)))
    sm: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    connected = await save_connection(
        sm,
        kms_from_settings(settings),
        tenant_id,
        mailbox,
        topic,
        grant.refresh_token,
        sub,
        scopes=grant.scopes,
        actor_id=user_id,
    )
    scheduled = await update_schedules(settings, sm)
    return _back(
        settings,
        "reconnected" if connected.reconnected else "connected",
        send="yes" if grant.can_send else "no",
        schedules="ok" if scheduled else "pending",
    )


def _short(message: str) -> str:
    """Which check refused, as a code (the message itself stays in the log)."""
    for needle, code in (
        ("signed in as", "wrong_account"),
        ("scope", "scope"),
        ("refresh token", "no_refresh_token"),
        ("watch", "watch"),
    ):
        if needle in message:
            return code
    return "google"
