"""The platform console's "E-mail sender" (6.6d, ADR-043 amendment): connect the Gmail
mailbox platform e-mails are sent from (`PLATFORM_MAILER=gmail`).

    GET    /api/v1/platform/mailbox            any staff: the status ("Sending as <address>")
    POST   /api/v1/platform/mailbox/start      platform_admin: {authorization_url} + a sealed
                                               10-minute cookie (state + PKCE verifier)
    GET    /api/v1/platform/mailbox/callback   Google's redirect: checks, stores, then 303 to
                                               /platform?mailbox=<result>
    DELETE /api/v1/platform/mailbox            platform_admin: disconnect (token revoked at
                                               Google, best effort; the row deleted)

The same shape as the tenant mailbox flow (`api/mailbox.py`): the Web OAuth client
(`GMAIL_OAUTH_CLIENT_*`), redirect URI `<PUBLIC_WEB_URL>/api/v1/platform/mailbox/callback`
(registered at Google each EKS session, as the tenant one), `state` + PKCE sealed into an
HttpOnly, Secure, SameSite=Lax cookie on this path only (AES-256-GCM, SSO_FLOW_KEY, its own
AAD). The scope is `gmail.send` + `openid email` only (`onboarding/platform_mailbox.py` says
why); a grant with more or less is refused and never stored. Failures go back to the console
as one short code; the detail goes to the log. No token in a URL or a log line.
"""

from __future__ import annotations

import datetime as dt
import logging
import secrets
import uuid
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Cookie, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from cashflow.api.auth import NO_STORE
from cashflow.api.deps import anonymous_rate_limit
from cashflow.api.platform import CurrentStaff, PlatformAdmin
from cashflow.api.problems import ProblemError
from cashflow.auth.oidc import random_value
from cashflow.auth.sso_flow import FlowError, load_key, seal, unseal
from cashflow.config import PlatformMailerKind, Settings
from cashflow.connectors.mail.gmail import GmailApp, gmail_app_from_settings
from cashflow.connectors.mail.gmail_connect import ConnectError
from cashflow.onboarding import platform_mailbox as pm
from cashflow.security.envelope import Kms, kms_from_settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/platform/mailbox", tags=["platform"])
CALLBACK_PATH = "/api/v1/platform/mailbox/callback"
FLOW_COOKIE = "__Secure-platform-mailbox-flow"
FLOW_PATH = "/api/v1/platform/mailbox"
_AAD = b"cashflow platform mailbox connect v1"  # never unseals a tenant or SSO flow value


class MailboxStatus(BaseModel):
    mailer: str  # PLATFORM_MAILER: only `gmail` sends from this mailbox
    available: bool  # our Google OAuth client + the flow key are configured here
    redirect_uri: str  # what the Google client must list (Authorized redirect URIs)
    connected: bool
    address: str | None
    connected_at: dt.datetime | None
    sent_today: int
    daily_cap: int
    last_error: str | None


class StartOut(BaseModel):
    authorization_url: str


def redirect_uri(settings: Settings) -> str:
    return settings.public_web_url.rstrip("/") + CALLBACK_PATH


def gmail_app(request: Request) -> GmailApp | None:
    """Our Google client (tests put a fake Google's here)."""
    app: GmailApp | None = getattr(request.app.state, "gmail_app", None)
    return app or gmail_app_from_settings(request.app.state.settings)


def kms(request: Request) -> Kms:
    found: Kms | None = getattr(request.app.state, "kms", None)
    return found or kms_from_settings(request.app.state.settings)


@router.get("")
async def status(staff: CurrentStaff, request: Request) -> MailboxStatus:
    settings: Settings = request.app.state.settings
    mailbox = await pm.load_mailbox(request.app.state.sessionmaker)
    today = dt.datetime.now(dt.UTC).date()
    return MailboxStatus(
        mailer=settings.platform_mailer.value,
        available=gmail_app(request) is not None and settings.sso_flow_key is not None,
        redirect_uri=redirect_uri(settings),
        connected=mailbox is not None,
        address=mailbox.address if mailbox else None,
        connected_at=mailbox.connected_at if mailbox else None,
        sent_today=mailbox.sent_today if mailbox and mailbox.sent_on == today else 0,
        daily_cap=settings.platform_mail_daily_cap,
        last_error=mailbox.last_error if mailbox else None,
    )


@router.post("/start", response_model=StartOut)
async def start(staff: PlatformAdmin, request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    app = gmail_app(request)
    if app is None or settings.sso_flow_key is None:
        raise ProblemError(
            "gmail_unavailable",
            "Gmail can't be connected here: GMAIL_OAUTH_CLIENT_ID / _SECRET or SSO_FLOW_KEY unset",
            409,
        )
    state, verifier = random_value(), random_value()
    url = pm.authorization_url(app, redirect_uri(settings), state, verifier)
    flow = seal(
        load_key(settings.sso_flow_key.get_secret_value()),
        {"u": str(staff.user_id), "s": state, "v": verifier},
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
    query = urlencode({"mailbox": result} | extra)
    response = RedirectResponse(
        f"{settings.public_web_url.rstrip('/')}/platform?{query}", status_code=303
    )
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True)
    response.headers.update(NO_STORE)
    return response


def _short(message: str) -> str:
    """Which check refused, as a code (the message itself stays in the log)."""
    for needle, code in (
        ("scope", "scope"),
        ("refresh token", "no_refresh_token"),
        ("ID token", "no_address"),
        ("not verified", "no_address"),
    ):
        if needle in message:
            return code
    return "google"


@router.get(
    "/callback",
    response_class=RedirectResponse,
    status_code=303,
    dependencies=[Depends(anonymous_rate_limit)],
    responses={303: {"description": "To /platform?mailbox=connected (or an error code)"}},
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
        return _back(settings, "cancelled")
    if not state or not code or not secrets.compare_digest(state, str(started["s"])):
        log.warning("platform mailbox callback with a state that isn't ours")
        return _back(settings, "failed")
    try:
        address, grant = await pm.exchange(app, code, redirect_uri(settings), str(started["v"]))
    except ConnectError as exc:
        log.warning("platform mailbox connect refused", extra={"why": str(exc)})
        return _back(settings, "refused", reason=_short(str(exc)))
    replaced = await pm.save_mailbox(
        request.app.state.sessionmaker,
        kms(request),
        address=address,
        refresh_token=grant.refresh_token,
        scopes=grant.scopes,
        actor_id=uuid.UUID(str(started["u"])),
    )
    return _back(
        settings,
        "reconnected" if replaced else "connected",
        mailer="on" if settings.platform_mailer is PlatformMailerKind.GMAIL else "off",
    )


class MailboxDisconnected(BaseModel):
    disconnected: bool


@router.delete("")
async def disconnect(staff: PlatformAdmin, request: Request) -> MailboxDisconnected:
    address = await pm.disconnect_mailbox(
        request.app.state.sessionmaker, kms(request), gmail_app(request), staff.user_id
    )
    return MailboxDisconnected(disconnected=address is not None)
