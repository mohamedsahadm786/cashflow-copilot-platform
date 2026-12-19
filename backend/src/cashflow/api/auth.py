"""Auth endpoints (docs/BLUEPRINT.md sections 11 and 12).

    POST /api/v1/auth/login     tenant + email + password -> access token (body) + refresh cookie
    POST /api/v1/auth/refresh   refresh cookie -> new access token + new refresh cookie
    POST /api/v1/auth/logout    revoke the refresh token's family, clear the cookie
    GET  /api/v1/me             who am I (needs an access token)
    GET  /.well-known/jwks.json the public keys that verify access tokens

The refresh token only ever travels in an HttpOnly cookie (JavaScript can't read it, so an
XSS bug can't steal it), limited to `/api/v1/auth` and `SameSite=Strict` (another site
can't make the browser send it). The access token lives in the web app's memory only.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select

from cashflow.api.deps import CurrentPrincipal, TenantSession, anonymous_rate_limit
from cashflow.api.problems import ProblemError
from cashflow.auth.login_limits import LimiterUnavailableError, LoginLimitedError
from cashflow.auth.permissions import ROLE_PERMISSIONS
from cashflow.auth.service import (
    AccountLockedError,
    AuthService,
    InvalidCredentialsError,
    InvalidRefreshError,
    IssuedTokens,
)
from cashflow.auth.tokens import REFRESH_TOKEN_TTL, TokenIssuer
from cashflow.db.models.access import ApprovalLimit, Tenant, User

REFRESH_COOKIE = "__Secure-refresh"  # the prefix makes browsers insist on Secure
COOKIE_PATH = "/api/v1/auth"
# RFC 6749: token responses must not be cached by the browser or any proxy.
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

router = APIRouter(prefix="/api/v1")
wellknown = APIRouter()


class LoginRequest(BaseModel):
    tenant: str = Field(min_length=2, max_length=63, description="Company code (tenant slug)")
    email: str = Field(min_length=3, max_length=254)
    # The upper bound stops someone from making us hash a megabyte.
    password: SecretStr = Field(min_length=1, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105  (the OAuth token type, not a secret)
    expires_in: int


class MyLimit(BaseModel):
    action_type: str
    max_amount: str | None  # a decimal string, e.g. "25000.00"; None = no amount (emails)


class MeResponse(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: str
    tenant_id: str
    tenant_slug: str
    tenant_name: str
    approval_limits: list[MyLimit]  # empty = this role can't approve anything
    # P1-07 (19 Dec live test): what this role may do, from the server's own table, so the web
    # app hides what it would refuse (a tenant_admin saw "Upload bank file" and got a 403).
    permissions: list[str]


def _service(request: Request) -> AuthService:
    service: AuthService = request.app.state.auth_service
    return service


def set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """The one place the refresh cookie is set: password login, refresh, SSO (2.7)."""
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        path=COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _token_response(tokens: IssuedTokens, response: Response) -> TokenResponse:
    response.headers.update(NO_STORE)
    set_refresh_cookie(response, tokens.refresh_token)
    return TokenResponse(access_token=tokens.access_token, expires_in=tokens.expires_in)


def _invalid_login() -> ProblemError:
    # One message for a wrong company code, an unknown email and a wrong password.
    return ProblemError("invalid-credentials", "Invalid company code, email or password", 401)


@router.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response) -> TokenResponse:
    ip = request.client.host if request.client else None
    try:
        tokens = await _service(request).login(
            body.tenant.strip(), body.email.strip(), body.password.get_secret_value(), ip
        )
    except InvalidCredentialsError:
        raise _invalid_login() from None
    except AccountLockedError:
        raise ProblemError(
            "account-locked",
            "Account locked",
            403,
            detail="Too many failed logins. Reset your password or ask your administrator.",
        ) from None
    except LoginLimitedError as exc:
        raise ProblemError(
            "too-many-attempts",
            "Too many login attempts",
            429,
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    except LimiterUnavailableError:
        # Fail closed: without the limiter, nothing would stop password guessing.
        raise ProblemError(
            "login-unavailable",
            "Login is temporarily unavailable",
            503,
            headers={"Retry-After": "30"},
        ) from None
    return _token_response(tokens, response)


@router.post("/auth/refresh", dependencies=[Depends(anonymous_rate_limit)])
async def refresh(
    request: Request,
    response: Response,
    token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> TokenResponse:
    if not token:
        raise ProblemError("invalid-refresh", "Session expired, please log in again", 401)
    try:
        tokens = await _service(request).refresh(token)
    except InvalidRefreshError:
        # Clear the dead cookie, so the browser stops sending it.
        raise ProblemError(
            "invalid-refresh",
            "Session expired, please log in again",
            401,
            headers={"Set-Cookie": _expired_cookie()},
        ) from None
    return _token_response(tokens, response)


@router.post("/auth/logout", status_code=204, dependencies=[Depends(anonymous_rate_limit)])
async def logout(
    request: Request,
    response: Response,
    token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> None:
    await _service(request).logout(token)
    response.headers["Set-Cookie"] = _expired_cookie()


def _expired_cookie() -> str:
    return f"{REFRESH_COOKIE}=; Max-Age=0; Path={COOKIE_PATH}; Secure; HttpOnly; SameSite=Strict"


@router.get("/me")
async def me(principal: CurrentPrincipal, session: TenantSession) -> MeResponse:
    row = (
        await session.execute(
            select(User, Tenant)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(User.id == principal.user_id)
        )
    ).one_or_none()
    if row is None:  # deleted since the token was issued
        raise ProblemError("unauthenticated", "Authentication required", 401)
    user, tenant = row
    limits = (
        (await session.execute(select(ApprovalLimit).where(ApprovalLimit.role == user.role)))
        .scalars()
        .all()
    )
    return MeResponse(
        user_id=str(user.id),
        email=user.email,
        display_name=user.display_name,
        role=user.role.value,
        tenant_id=str(tenant.id),
        tenant_slug=tenant.slug,
        tenant_name=tenant.name,
        approval_limits=[
            MyLimit(
                action_type=lim.action_type.value,
                max_amount=None if lim.max_amount is None else f"{lim.max_amount:.2f}",
            )
            for lim in sorted(limits, key=lambda lim: lim.action_type.value)
        ],
        permissions=sorted(p.value for p in ROLE_PERMISSIONS[user.role]),
    )


@wellknown.get("/.well-known/jwks.json", dependencies=[Depends(anonymous_rate_limit)])
async def jwks(request: Request, response: Response) -> dict[str, list[dict[str, str]]]:
    issuer: TokenIssuer = request.app.state.token_issuer
    response.headers["Cache-Control"] = "public, max-age=300"
    return issuer.jwks()
