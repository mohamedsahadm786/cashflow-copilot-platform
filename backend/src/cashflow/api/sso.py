"""SSO login endpoints (docs/BLUEPRINT.md sections 11 and 12.2; phase 2.7).

    GET /api/v1/auth/sso/{entra|google}/start?tenant=rimalcrest[&next=/oauth/consent?…]
                                                                  → 302 to Microsoft / Google
    GET /api/v1/auth/sso/callback?code=…&state=…                  → 303 to the web app

`next` (Demo 4 finding 1): the page to return to after signing in, e.g. the MCP consent
screen. Only our own relative paths pass (`cashflow.auth.return_path`, no open redirect); it
travels inside the sealed flow cookie, so nobody can change it between start and callback.

Browser navigations, not API calls: both answer with a redirect. Success sets the same
refresh cookie as a password login and sends the browser to the web app, which then asks
`POST /auth/refresh` for an access token as usual: no token ever travels in a URL. A failure
goes back to the login page with one short code (`?sso_error=…`); the detail goes to the log
and, once the tenant is known, to its audit log, never to the browser.
"""

from __future__ import annotations

import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Cookie, Depends, Query, Request
from fastapi.responses import RedirectResponse

from cashflow.api.auth import NO_STORE, set_refresh_cookie
from cashflow.api.deps import anonymous_rate_limit
from cashflow.auth.lookups import find_sso_config
from cashflow.auth.oidc import (
    OidcClient,
    OidcError,
    authorization_url,
    pkce_challenge,
    random_value,
)
from cashflow.auth.return_path import safe_return_path
from cashflow.auth.service import AuthService, IssuedTokens
from cashflow.auth.sso import SsoConfig, SsoRefusedError, identity_from
from cashflow.auth.sso_flow import (
    FLOW_COOKIE,
    FLOW_PATH,
    FLOW_TTL_S,
    FlowError,
    load_key,
    seal,
    unseal,
)
from cashflow.config import Settings
from cashflow.db.enums import SsoProvider

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth/sso", dependencies=[Depends(anonymous_rate_limit)])
CALLBACK_PATH = "/api/v1/auth/sso/callback"


def _client(settings: Settings, provider: SsoProvider) -> tuple[str, str] | None:
    """Our app registration at the provider; None = that provider is switched off."""
    if provider is SsoProvider.ENTRA:
        cid, secret = settings.oidc_entra_client_id, settings.oidc_entra_client_secret
    else:
        cid, secret = settings.oidc_google_client_id, settings.oidc_google_client_secret
    return (cid, secret.get_secret_value()) if cid and secret else None


def _redirect_uri(settings: Settings) -> str:
    """The browser's origin (the web app proxies /api), so the refresh cookie lands there."""
    return settings.public_web_url.rstrip("/") + CALLBACK_PATH


def _back_to_login(settings: Settings, code: str, next_path: str | None = None) -> RedirectResponse:
    url = f"{settings.public_web_url.rstrip('/')}/login?sso_error={code}"
    if (safe := safe_return_path(next_path)) is not None:
        url += "&" + urlencode({"next": safe})  # the next try still returns there
    response = RedirectResponse(url, status_code=303)
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True)
    response.headers.update(NO_STORE)
    return response


@router.get(
    "/{provider}/start",
    response_class=RedirectResponse,
    status_code=302,
    responses={
        302: {"description": "To the provider's sign-in page (or back to /login?sso_error=…)"}
    },
)
async def sso_start(
    provider: SsoProvider,
    request: Request,
    tenant: Annotated[str, Query(min_length=2, max_length=63, description="Company code")],
    next_path: Annotated[
        str | None,
        Query(
            alias="next",
            max_length=2048,
            description="Our own page to return to after sign-in (relative path); else ignored",
        ),
    ] = None,
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    client, key = _client(settings, provider), settings.sso_flow_key
    slug = tenant.strip().lower()
    back = safe_return_path(next_path)  # anything else is dropped, never followed
    # The same answer whether the company code is unknown or simply has no SSO set up.
    config = await find_sso_config(request.app.state.sessionmaker, slug, provider)
    if client is None or key is None or config is None:
        return _back_to_login(settings, "unavailable", back)
    oidc: OidcClient = request.app.state.oidc
    try:
        meta = await oidc.metadata(config.discovery_url)
    except OidcError as exc:
        log.warning("sso provider unreachable", extra={"provider": provider, "why": str(exc)})
        return _back_to_login(settings, "unavailable", back)

    state, nonce, verifier = random_value(), random_value(), random_value()
    url = authorization_url(
        meta,
        client[0],
        _redirect_uri(settings),
        state,
        nonce,
        pkce_challenge(verifier),
        config.authorization_extras(),
    )
    payload = {"p": provider.value, "slug": slug, "s": state, "n": nonce, "v": verifier}
    if back is not None:
        payload["r"] = back
    flow = seal(load_key(key.get_secret_value()), payload)
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        FLOW_COOKIE,
        flow,
        max_age=FLOW_TTL_S,
        path=FLOW_PATH,
        secure=True,
        httponly=True,
        samesite="lax",  # sent on the provider's top-level redirect back to us
    )
    response.headers.update(NO_STORE)
    return response


@router.get(
    "/callback",
    response_class=RedirectResponse,
    status_code=303,
    responses={303: {"description": "To the web app, signed in; or to /login?sso_error=…"}},
)
async def sso_callback(
    request: Request,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
    flow: Annotated[str | None, Cookie(alias=FLOW_COOKIE)] = None,
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    key = settings.sso_flow_key
    if not flow or key is None:
        return _back_to_login(settings, "expired")  # took > 10 min, or not our login at all
    try:
        started = unseal(load_key(key.get_secret_value()), flow)
    except FlowError:
        return _back_to_login(settings, "expired")
    back = safe_return_path(started.get("r"))  # re-checked: defence in depth
    if error is not None:
        return _back_to_login(settings, "cancelled", back)  # e.g. the user said no (access_denied)
    # The answer belongs to the login this browser started (CSRF, RFC 9700 §2.1).
    if not state or not code or state != started["s"]:
        log.warning("sso callback with a state that isn't ours")
        return _back_to_login(settings, "failed", back)

    provider = SsoProvider(started["p"])
    client = _client(settings, provider)
    config = await find_sso_config(request.app.state.sessionmaker, started["slug"], provider)
    if client is None or config is None:
        return _back_to_login(settings, "unavailable", back)
    try:
        tokens = await _finish(request, config, client, code, started)
    except OidcError as exc:
        log.warning("sso token refused", extra={"provider": provider, "why": str(exc)})
        return _back_to_login(settings, "failed", back)
    except SsoRefusedError as exc:
        service: AuthService = request.app.state.auth_service
        await service.audit_sso_refused(config, exc.reason)
        return _back_to_login(settings, "not_allowed", back)

    target = settings.public_web_url.rstrip("/") + (back or "/")
    response = RedirectResponse(target, status_code=303)
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=True, httponly=True)
    set_refresh_cookie(response, tokens.refresh_token)
    response.headers.update(NO_STORE)
    return response


async def _finish(
    request: Request,
    config: SsoConfig,
    client: tuple[str, str],
    code: str,
    started: dict[str, str],
) -> IssuedTokens:
    oidc: OidcClient = request.app.state.oidc
    settings: Settings = request.app.state.settings
    meta = await oidc.metadata(config.discovery_url)
    id_token = await oidc.exchange_code(
        meta, client[0], client[1], code, _redirect_uri(settings), started["v"]
    )
    claims = await oidc.verify_id_token(
        config.discovery_url, id_token, client[0], started["n"], config.issuers
    )
    service: AuthService = request.app.state.auth_service
    return await service.sso_login(config, identity_from(config, claims))
