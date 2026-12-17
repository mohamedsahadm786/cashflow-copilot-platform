"""The OAuth 2.1 authorization server for MCP clients (4.4, ADR-030; `cashflow.oauth`).

    GET  /.well-known/oauth-authorization-server   RFC 8414 metadata (S256 only, no DCR)
    GET  /api/v1/oauth/authorize                   checks the request → 303 to the consent
                                                   page (or back to the client with an error)
    GET  /api/v1/oauth/consent?request=…           what the consent page shows (signed in)
    POST /api/v1/oauth/consent {request, allow}    the person's decision → where to go next
    POST /api/v1/oauth/token                       code → tokens; refresh (rotation)
    POST /api/v1/oauth/revoke                      RFC 7009
    POST /api/v1/oauth/register                    6.6c: RFC 7591 Dynamic Client Registration
                                                   (AI-app callback hosts only; A9 per IP)

6.6c: a confidential client authenticates with client_secret_post (form) or
client_secret_basic (`Authorization: Basic`, RFC 6749 §2.3.1: both parts form-urlencoded);
the metadata advertises `none`, `client_secret_post`, `client_secret_basic`.

The token and revoke endpoints speak OAuth, not problem+json: a form body
(`application/x-www-form-urlencoded`, read by hand: at most 8 KB, each parameter once, no
form library) and RFC 6749 §5.2 JSON errors (`{"error": …}`), `Cache-Control: no-store`.
The authorization server's endpoints are rate-limited per IP (A5); the consent endpoints
need our normal signed-in session (an API token, never an MCP one).
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Annotated
from urllib.parse import parse_qsl, unquote_plus

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import undefer

from cashflow.api.deps import CurrentPrincipal, TenantSession, anonymous_rate_limit
from cashflow.api.problems import ProblemError
from cashflow.auth.login_limits import client_key
from cashflow.db.models.access import Tenant, User
from cashflow.oauth import scopes as sc
from cashflow.oauth.clients import APP_NAMES, is_loopback, redirect_host
from cashflow.oauth.resource import AS_METADATA_PATH
from cashflow.oauth.service import AuthorizeError, OAuthError, OAuthService
from cashflow.ratelimit import RateLimitedError

MAX_FORM_BYTES = 8 * 1024
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

router = APIRouter(prefix="/api/v1/oauth", dependencies=[Depends(anonymous_rate_limit)])
consent_router = APIRouter(prefix="/api/v1/oauth")
wellknown = APIRouter()


class OAuthServerMetadata(BaseModel):
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    revocation_endpoint: str
    response_types_supported: list[str]
    grant_types_supported: list[str]
    code_challenge_methods_supported: list[str]
    token_endpoint_auth_methods_supported: list[str]
    revocation_endpoint_auth_methods_supported: list[str]
    scopes_supported: list[str]
    authorization_response_iss_parameter_supported: bool
    client_id_metadata_document_supported: bool
    registration_endpoint: str | None = None  # 6.6c: only when DCR is open


class ConsentScope(BaseModel):
    name: str
    description: str
    allowed_for_role: bool  # False: granted but useless for this role (e.g. a viewer proposing)


class ConsentDetails(BaseModel):
    client_id: str
    client_name: str
    redirect_uri: str
    redirect_host: str
    redirect_is_local: bool  # the MCP spec: warn for a localhost-only redirect URI
    app: str  # 6.6c: claude-code / claude-ai / chatgpt / other
    app_name: str
    app_allowed: bool  # False: the company switched this app off (Allow is refused)
    resource: str
    scopes: list[ConsentScope]
    user_name: str
    user_email: str
    role: str
    tenant_name: str


class ConsentDecision(BaseModel):
    request: str = Field(min_length=10, max_length=4000)
    allow: bool


class ConsentRedirect(BaseModel):
    redirect_to: str


class OAuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105  (the OAuth token type, not a secret)
    expires_in: int
    refresh_token: str
    scope: str


def _service(request: Request) -> OAuthService:
    service: OAuthService = request.app.state.oauth
    if not service.configured:
        raise ProblemError("not-configured", "MCP authorization is not configured", 404)
    return service


def _oauth_error(exc: OAuthError) -> JSONResponse:
    headers = dict(NO_STORE)
    if exc.status == 401:
        headers["WWW-Authenticate"] = 'Basic realm="oauth"'  # RFC 6749 §5.2 invalid_client
    return JSONResponse(
        {"error": exc.error, "error_description": exc.description},
        status_code=exc.status,
        headers=headers,
    )


async def _form(request: Request) -> dict[str, str]:
    """The urlencoded body, parsed strictly: a repeated parameter is an error (RFC 6749 §3.2)."""
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != "application/x-www-form-urlencoded":
        raise OAuthError("invalid_request", "use application/x-www-form-urlencoded")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            raise OAuthError("invalid_request", "the request body is too large")
    try:
        pairs = parse_qsl(body.decode("utf-8"), keep_blank_values=False, strict_parsing=False)
    except UnicodeDecodeError:
        raise OAuthError("invalid_request", "the body is not UTF-8") from None
    form: dict[str, str] = {}
    for key, value in pairs:
        if key in form:
            raise OAuthError("invalid_request", f"{key} is repeated")
        form[key] = value
    return form


def _with_basic_auth(form: dict[str, str], request: Request) -> dict[str, str]:
    """client_secret_basic (RFC 6749 §2.3.1) folded into the form: `Authorization: Basic
    base64(urlencode(id):urlencode(secret))`. Both ways at once is an error (§2.3)."""
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return form
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise OAuthError("invalid_client", "malformed Basic credentials", 401) from None
    client_id, sep, secret = raw.partition(":")
    if not sep:
        raise OAuthError("invalid_client", "malformed Basic credentials", 401)
    client_id, secret = unquote_plus(client_id), unquote_plus(secret)
    if "client_secret" in form or form.get("client_id", client_id) != client_id:
        raise OAuthError("invalid_request", "use one client authentication method")
    return form | {"client_id": client_id, "client_secret": secret}


MAX_REGISTRATION_BYTES = 8 * 1024


class ClientRegistration(BaseModel):
    """RFC 7591 §3.2.1 (what `register` answers)."""

    client_id: str
    client_id_issued_at: int
    client_name: str
    redirect_uris: list[str]
    grant_types: list[str]
    response_types: list[str]
    token_endpoint_auth_method: str
    client_secret: str | None = None  # confidential only, shown once
    client_secret_expires_at: int | None = None  # 0 = never


@router.post(
    "/register",
    status_code=201,
    response_model=ClientRegistration,
    response_model_exclude_none=True,
    responses={400: {"description": "RFC 7591 §3.2.2 error"}, 404: {"description": "DCR off"}},
)
async def register(request: Request) -> Response:
    """RFC 7591 Dynamic Client Registration (6.6c): AI-app callback hosts only (else
    `invalid_redirect_uri`), A9 10 per hour per IP, audited in the platform audit log. No
    initial access token: what a registered client can do is still only ask a person, who
    must sign in and consent; the redirect allowlist keeps codes on Claude's / ChatGPT's own
    callbacks."""
    service: OAuthService = request.app.state.oauth
    if not service.registration_open:
        raise ProblemError("not-found", "Client registration is not offered here", 404)
    ip = client_key(request.client.host if request.client else None)
    try:
        await request.app.state.rate_limiter.enforce(
            f"rl:dcr:{ip}", request.app.state.rate_rules.dcr
        )
    except RateLimitedError as exc:
        return JSONResponse(
            {"error": "slow_down", "error_description": "too many registrations; retry later"},
            status_code=429,
            headers=NO_STORE | {"Retry-After": str(exc.decision.retry_after)},
        )
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_REGISTRATION_BYTES:
            return _oauth_error(OAuthError("invalid_client_metadata", "the body is too large"))
    try:
        metadata = json.loads(body or b"null")
    except (ValueError, UnicodeDecodeError):
        return _oauth_error(OAuthError("invalid_client_metadata", "the body is not JSON"))
    if not isinstance(metadata, dict):
        return _oauth_error(OAuthError("invalid_client_metadata", "a JSON object is expected"))
    try:
        answer = await service.register(metadata, ip)
    except OAuthError as exc:
        return _oauth_error(exc)
    return JSONResponse(answer, status_code=201, headers=NO_STORE)


@wellknown.get(
    AS_METADATA_PATH,
    dependencies=[Depends(anonymous_rate_limit)],
    response_model_exclude_none=True,
)
async def authorization_server_metadata(request: Request) -> OAuthServerMetadata:
    service: OAuthService = request.app.state.oauth
    base = service.issuer_url
    return OAuthServerMetadata(
        issuer=base,
        authorization_endpoint=f"{base}/api/v1/oauth/authorize",
        token_endpoint=f"{base}/api/v1/oauth/token",
        revocation_endpoint=f"{base}/api/v1/oauth/revoke",
        response_types_supported=["code"],
        grant_types_supported=["authorization_code", "refresh_token"],
        code_challenge_methods_supported=["S256"],
        # Public clients (PKCE) + 6.6c confidential ones. "none" listed first: Claude picks its
        # public client when "none" is supported (claude.com/docs/connectors/building/
        # authentication).
        token_endpoint_auth_methods_supported=["none", "client_secret_post", "client_secret_basic"],
        revocation_endpoint_auth_methods_supported=[
            "none",
            "client_secret_post",
            "client_secret_basic",
        ],
        scopes_supported=list(sc.SUPPORTED),
        authorization_response_iss_parameter_supported=True,
        client_id_metadata_document_supported=False,  # not built (ADR-043): DCR instead
        registration_endpoint=f"{base}/api/v1/oauth/register"
        if service.registration_open
        else None,
    )


@router.get(
    "/authorize",
    status_code=303,
    response_class=RedirectResponse,
    responses={303: {"description": "To the consent page; or back to the client with ?error="}},
)
async def authorize(request: Request) -> Response:
    service = _service(request)
    params: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key in params:
            raise ProblemError(
                "invalid-request", "Invalid authorization request", 400, detail=f"{key} is repeated"
            )
        params[key] = value
    try:
        _, sealed = await service.check_request(params)
    except AuthorizeError as exc:
        raise ProblemError(
            "invalid-authorization-request", "Invalid authorization request", 400, detail=str(exc)
        ) from None
    except OAuthError as exc:
        # The client and its exact redirect URI were checked first, so this redirect is safe.
        await service.client(params.get("client_id"), params.get("redirect_uri"))
        target = service.error_redirect(
            params["redirect_uri"], exc.error, params.get("state"), exc.description
        )
        return RedirectResponse(target, status_code=303, headers=NO_STORE)
    web = request.app.state.settings.public_web_url.rstrip("/")
    return RedirectResponse(
        f"{web}/oauth/consent?request={sealed}", status_code=303, headers=NO_STORE
    )


@consent_router.get("/consent")
async def consent_details(
    request: Request,
    principal: CurrentPrincipal,
    session: TenantSession,
    sealed: Annotated[str, Query(alias="request", min_length=10, max_length=4000)],
) -> ConsentDetails:
    service = _service(request)
    try:
        req = await service.open_request(sealed)
    except OAuthError as exc:
        raise ProblemError(
            "invalid-request", "Invalid authorization request", 400, detail=exc.description
        ) from None
    row = (
        await session.execute(
            select(User, Tenant)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(User.id == principal.user_id)
            .options(undefer(Tenant.mcp_allowed_apps))
        )
    ).one_or_none()
    if row is None:
        raise ProblemError("unauthenticated", "Authentication required", 401)
    user, tenant = row
    return ConsentDetails(
        client_id=req.client.client_id,
        client_name=req.client.name,
        redirect_uri=req.redirect_uri,
        redirect_host=redirect_host(req.redirect_uri),
        redirect_is_local=is_loopback(req.redirect_uri),
        app=req.client.app.value,
        app_name=APP_NAMES[req.client.app],
        app_allowed=req.client.app.value in (tenant.mcp_allowed_apps or []),
        resource=req.resource,
        scopes=[
            ConsentScope(
                name=s,
                description=sc.SCOPES[s].description,
                allowed_for_role=sc.role_allows(principal.role, s),
            )
            for s in req.scopes
        ],
        user_name=user.display_name,
        user_email=user.email,
        role=principal.role.value,
        tenant_name=tenant.name,
    )


@consent_router.post("/consent")
async def consent_decide(
    body: ConsentDecision, request: Request, principal: CurrentPrincipal
) -> ConsentRedirect:
    service = _service(request)
    try:
        target = await service.consent(
            principal.tenant_id, principal.user_id, principal.role, body.request, body.allow
        )
    except OAuthError as exc:
        raise ProblemError(
            "invalid-request", "Invalid authorization request", 400, detail=exc.description
        ) from None
    return ConsentRedirect(redirect_to=target)


@router.post(
    "/token",
    response_model=OAuthTokenResponse,
    responses={400: {"description": "RFC 6749 §5.2 error"}},
)
async def token(request: Request) -> Response:
    service = _service(request)
    try:
        form = _with_basic_auth(await _form(request), request)
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            tokens = await service.exchange_code(form)
        elif grant_type == "refresh_token":
            tokens = await service.refresh(form)
        else:
            raise OAuthError("unsupported_grant_type", "authorization_code or refresh_token")
    except OAuthError as exc:
        return _oauth_error(exc)
    response = OAuthTokenResponse(
        access_token=tokens.access_token,
        expires_in=tokens.expires_in,
        refresh_token=tokens.refresh_token,
        scope=tokens.scope,
    )
    return JSONResponse(response.model_dump(), headers=NO_STORE)


class OAuthRevokeAck(BaseModel):
    """RFC 7009 §2.2: 200 whether or not the token was known (nothing to learn from it)."""

    revoked: bool = True


@router.post("/revoke", response_model=OAuthRevokeAck)
async def revoke(request: Request) -> Response:
    service = _service(request)
    try:
        form = _with_basic_auth(await _form(request), request)
    except OAuthError as exc:
        return _oauth_error(exc)
    await service.revoke(form.get("token"), form.get("client_id"), form.get("client_secret"))
    return JSONResponse(OAuthRevokeAck().model_dump(), headers=NO_STORE)
