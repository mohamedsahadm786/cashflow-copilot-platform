"""The OAuth 2.1 authorization server for MCP clients (4.4, ADR-030; `cashflow.oauth`).

    GET  /.well-known/oauth-authorization-server   RFC 8414 metadata (S256 only, no DCR)
    GET  /api/v1/oauth/authorize                   checks the request → 303 to the consent
                                                   page (or back to the client with an error)
    GET  /api/v1/oauth/consent?request=…           what the consent page shows (signed in)
    POST /api/v1/oauth/consent {request, allow}    the person's decision → where to go next
    POST /api/v1/oauth/token                       code → tokens; refresh (rotation)
    POST /api/v1/oauth/revoke                      RFC 7009

The token and revoke endpoints speak OAuth, not problem+json: a form body
(`application/x-www-form-urlencoded`, read by hand: at most 8 KB, each parameter once, no
form library) and RFC 6749 §5.2 JSON errors (`{"error": …}`), `Cache-Control: no-store`.
The authorization server's endpoints are rate-limited per IP (A5); the consent endpoints
need our normal signed-in session (an API token, never an MCP one).
"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from cashflow.api.deps import CurrentPrincipal, TenantSession, anonymous_rate_limit
from cashflow.api.problems import ProblemError
from cashflow.db.models.access import Tenant, User
from cashflow.oauth import scopes as sc
from cashflow.oauth.resource import AS_METADATA_PATH
from cashflow.oauth.service import AuthorizeError, OAuthError, OAuthService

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


@wellknown.get(AS_METADATA_PATH, dependencies=[Depends(anonymous_rate_limit)])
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
        token_endpoint_auth_methods_supported=["none"],  # public clients + PKCE
        revocation_endpoint_auth_methods_supported=["none"],
        scopes_supported=list(sc.SUPPORTED),
        authorization_response_iss_parameter_supported=True,
        client_id_metadata_document_supported=False,  # pre-registration only (ADR-030)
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
        client, sealed = service.check_request(params)
    except AuthorizeError as exc:
        raise ProblemError(
            "invalid-authorization-request", "Invalid authorization request", 400, detail=str(exc)
        ) from None
    except OAuthError as exc:
        # The client and its exact redirect URI were checked first, so this redirect is safe.
        client = service.client(params.get("client_id"), params.get("redirect_uri"))
        target = service.error_redirect(client, exc.error, params.get("state"), exc.description)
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
        req = service.open_request(sealed)
    except OAuthError as exc:
        raise ProblemError(
            "invalid-request", "Invalid authorization request", 400, detail=exc.description
        ) from None
    row = (
        await session.execute(
            select(User, Tenant)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(User.id == principal.user_id)
        )
    ).one_or_none()
    if row is None:
        raise ProblemError("unauthenticated", "Authentication required", 401)
    user, tenant = row
    return ConsentDetails(
        client_id=req.client.client_id,
        client_name=req.client.name,
        redirect_uri=req.client.redirect_uri,
        redirect_host=req.client.redirect_host,
        redirect_is_local=req.client.loopback,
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
        form = await _form(request)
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
        form = await _form(request)
    except OAuthError as exc:
        return _oauth_error(exc)
    await service.revoke(form.get("token"), form.get("client_id"))
    return JSONResponse(OAuthRevokeAck().model_dump(), headers=NO_STORE)
