"""The platform console's API (6.6c, ADR-043): our staff, never a tenant.

    GET  /api/v1/platform/status                 {needs_setup}: is the one-time setup open?
    POST /api/v1/platform/setup                  the setup token -> the first platform admin
                                                 (P3-22a: + an MFA pending token to enrol)
    POST /api/v1/platform/auth/login             staff e-mail + password -> an MFA pending
                                                 token only (P3-22a), never a session
    POST /api/v1/platform/auth/mfa/enrol/start   pending token -> a new TOTP secret + 10
                                                 recovery codes (shown once)
    POST /api/v1/platform/auth/mfa/enrol/confirm pending token + first code -> saved + tokens
    POST /api/v1/platform/auth/mfa/verify        pending token + code -> platform token
    POST /api/v1/platform/auth/mfa/recover       pending token + recovery code -> platform token
    POST /api/v1/platform/auth/refresh           the platform refresh cookie -> new tokens
    POST /api/v1/platform/auth/logout
    GET  /api/v1/platform/me
    GET  /api/v1/platform/tenants                platform_admin, platform_support: the
                                                 companies (name, code, status, tier, currency)
    POST /api/v1/platform/tenants                platform_admin: create a company + invite its
                                                 first admin (A8: 10 per hour per staff user)
    POST /api/v1/platform/tenants/{id}/first-admin-invite
                                                 platform_admin: a new link for the first admin,
                                                 only while they have never signed in
    GET  /api/v1/platform/staff                  platform_admin: our staff and their MFA state
    POST /api/v1/platform/staff/{id}/mfa-reset   platform_admin: another staff member enrols
                                                 again (P3-22a; their sessions end)

The platform token has the `cashflow-platform` audience (`auth/tokens.py`): every tenant
endpoint refuses it, and these refuse a tenant user's token. Its refresh cookie is
`__Secure-platform-refresh`, limited to `/api/v1/platform/auth`. The tenant id in the
first-admin path is the one place a URL names a tenant: a platform admin has no tenant of
their own; the action is limited to a person who never joined and is audited in that
tenant's chain and the platform log.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import text

from cashflow.api.auth import NO_STORE, TokenResponse
from cashflow.api.deps import anonymous_rate_limit
from cashflow.api.fields import TrimmedSecret
from cashflow.api.invites import InviteOut, deliver_invite
from cashflow.api.mailbox import update_schedules
from cashflow.api.problems import ProblemError
from cashflow.auth.login_limits import LimiterUnavailableError, LoginLimitedError
from cashflow.auth.passwords import WeakPasswordError
from cashflow.auth.tokens import REFRESH_TOKEN_TTL, InvalidTokenError, TokenIssuer
from cashflow.config import Settings, WorkflowsBackend
from cashflow.db.enums import PlatformRole, ResidencyTier
from cashflow.db.models.platform import PlatformUser
from cashflow.platform.mfa import (
    MfaLockedError,
    MfaStateError,
    PlatformMfaService,
    StaffNotFoundError,
    WrongCodeError,
)
from cashflow.platform.service import (
    MfaChallenge,
    PlatformAuthError,
    PlatformAuthService,
    PlatformTokens,
    SetupRefusedError,
)
from cashflow.platform.tenants import (
    CURRENCIES,
    CompanyError,
    NewCompany,
    create_company,
    resend_first_admin_invite,
)

PLATFORM_COOKIE = "__Secure-platform-refresh"
PLATFORM_COOKIE_PATH = "/api/v1/platform/auth"
_bearer = HTTPBearer(auto_error=False)

router = APIRouter(prefix="/api/v1/platform", tags=["platform"])
public = APIRouter(
    prefix="/api/v1/platform", tags=["platform"], dependencies=[Depends(anonymous_rate_limit)]
)


@dataclass(frozen=True, slots=True)
class Staff:
    user_id: uuid.UUID
    role: PlatformRole


async def current_staff(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Staff:
    if credentials is None:
        raise ProblemError(
            "unauthenticated",
            "Authentication required",
            401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    issuer: TokenIssuer = request.app.state.token_issuer
    try:
        claims = issuer.verify_platform_token(credentials.credentials)
    except InvalidTokenError:
        raise ProblemError(
            "unauthenticated",
            "Authentication required",
            401,
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        ) from None
    limiter, rules = request.app.state.rate_limiter, request.app.state.rate_rules
    await limiter.enforce(f"rl:platform:user:{claims.platform_user_id}", rules.user)
    return Staff(claims.platform_user_id, claims.role)


CurrentStaff = Annotated[Staff, Depends(current_staff)]


async def platform_admin(staff: CurrentStaff) -> Staff:
    if staff.role is not PlatformRole.PLATFORM_ADMIN:
        raise ProblemError(
            "forbidden", "Not allowed", 403, detail="Only a platform admin can do this."
        )
    return staff


PlatformAdmin = Annotated[Staff, Depends(platform_admin)]


def _service(request: Request) -> PlatformAuthService:
    service: PlatformAuthService = request.app.state.platform_auth
    return service


def _now(request: Request) -> dt.datetime:
    now: dt.datetime | None = getattr(request.app.state, "now", None)
    return now or dt.datetime.now(dt.UTC)


def _tokens(tokens: PlatformTokens, response: Response) -> TokenResponse:
    response.headers.update(NO_STORE)
    response.set_cookie(
        PLATFORM_COOKIE,
        tokens.refresh_token,
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        path=PLATFORM_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    return TokenResponse(access_token=tokens.access_token, expires_in=tokens.expires_in)


def _expired_cookie() -> str:
    return (
        f"{PLATFORM_COOKIE}=; Max-Age=0; Path={PLATFORM_COOKIE_PATH}; Secure; HttpOnly;"
        " SameSite=Strict"
    )


# ------------------------------------------------------------------ setup + session
class PlatformStatus(BaseModel):
    needs_setup: bool


@public.get("/status")
async def status(request: Request) -> PlatformStatus:
    return PlatformStatus(needs_setup=await _service(request).needs_setup())


class SetupBody(BaseModel):
    token: TrimmedSecret = Field(min_length=1, max_length=500)
    email: str = Field(min_length=3, max_length=254)
    display_name: str = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=1, max_length=1024)


class StaffMfaChallenge(BaseModel):
    """P3-22a: what a correct password (or the setup) gives: a 5-minute token that only the
    MFA steps accept, and which step comes next."""

    mfa_token: str
    next_step: Literal["enrol", "verify"]
    expires_in: int


def _challenge(c: MfaChallenge) -> StaffMfaChallenge:
    step: Literal["enrol", "verify"] = "verify" if c.next_step == "verify" else "enrol"
    return StaffMfaChallenge(mfa_token=c.mfa_token, next_step=step, expires_in=c.expires_in)


class SetupDone(BaseModel):
    created: bool = True
    challenge: StaffMfaChallenge  # P3-22a: the first admin enrols before any session


@public.post("/setup", status_code=201)
async def setup(body: SetupBody, request: Request, response: Response) -> SetupDone:
    if "@" not in body.email:
        raise ProblemError("invalid-email", "Not a valid e-mail address", 422)
    ip = request.client.host if request.client else None
    try:
        user_id = await _service(request).bootstrap(
            body.token.get_secret_value(),
            body.email,
            body.display_name,
            body.password.get_secret_value(),
            ip,
        )
    except WeakPasswordError as exc:
        raise ProblemError(
            "weak-password", "Choose a longer password", 422, detail=str(exc)
        ) from None
    except SetupRefusedError:
        raise ProblemError(
            "setup-refused",
            "Setup refused",
            403,
            detail="The setup is closed or the setup token is wrong.",
        ) from None
    response.headers.update(NO_STORE)
    return SetupDone(challenge=_challenge(await _service(request).challenge(user_id)))


class PlatformLogin(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=1024)


@public.post("/auth/login")
async def login(body: PlatformLogin, request: Request, response: Response) -> StaffMfaChallenge:
    ip = request.client.host if request.client else None
    try:
        challenge = await _service(request).login(body.email, body.password.get_secret_value(), ip)
    except PlatformAuthError:
        raise ProblemError("invalid-credentials", "Invalid email or password", 401) from None
    except LoginLimitedError as exc:
        raise ProblemError(
            "too-many-attempts",
            "Too many login attempts",
            429,
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    except LimiterUnavailableError:
        raise ProblemError(
            "login-unavailable",
            "Login is temporarily unavailable",
            503,
            headers={"Retry-After": "30"},
        ) from None
    response.headers.update(NO_STORE)
    return _challenge(challenge)


# ------------------------------------------------------------------ staff MFA (P3-22a)
def _mfa(request: Request) -> PlatformMfaService:
    service: PlatformMfaService = request.app.state.platform_mfa
    return service


def _pending_user(request: Request, token: SecretStr) -> uuid.UUID:
    issuer: TokenIssuer = request.app.state.token_issuer
    try:
        return issuer.verify_mfa_token(token.get_secret_value())
    except InvalidTokenError:
        raise ProblemError(
            "mfa-expired", "Sign in again", 401, detail="The sign-in took too long."
        ) from None


def _mfa_problem(exc: Exception) -> ProblemError:
    if isinstance(exc, MfaLockedError):
        return ProblemError(
            "mfa-locked",
            "Too many wrong codes",
            429,
            detail="Wait 15 minutes, then try again.",
            headers={"Retry-After": str(exc.retry_after)},
        )
    if isinstance(exc, MfaStateError):
        return ProblemError(exc.code, exc.message, 409)
    if isinstance(exc, WrongCodeError):
        return ProblemError(
            "invalid-code",
            "Wrong code",
            401,
            detail="The code is wrong or was already used. Wait for the next code.",
        )
    return ProblemError("mfa-expired", "Sign in again", 401)  # PlatformAuthError


_MFA_ERRORS = (MfaLockedError, MfaStateError, WrongCodeError, PlatformAuthError)


class StaffMfaPending(BaseModel):
    mfa_token: TrimmedSecret = Field(min_length=1, max_length=2000)


class StaffMfaCode(BaseModel):
    mfa_token: TrimmedSecret = Field(min_length=1, max_length=2000)
    code: str = Field(min_length=1, max_length=32)


class StaffMfaEnrolment(BaseModel):
    """Shown once: the app's secret (base32), the otpauth:// link and 10 recovery codes."""

    secret: str
    otpauth_uri: str
    recovery_codes: list[str]


@public.post("/auth/mfa/enrol/start")
async def mfa_enrol_start(
    body: StaffMfaPending, request: Request, response: Response
) -> StaffMfaEnrolment:
    user_id = _pending_user(request, body.mfa_token)
    try:
        enrolment = await _mfa(request).start_enrolment(user_id)
    except _MFA_ERRORS as exc:
        raise _mfa_problem(exc) from None
    response.headers.update(NO_STORE)
    return StaffMfaEnrolment(
        secret=enrolment.secret,
        otpauth_uri=enrolment.otpauth_uri,
        recovery_codes=enrolment.recovery_codes,
    )


@public.post("/auth/mfa/enrol/confirm")
async def mfa_enrol_confirm(
    body: StaffMfaCode, request: Request, response: Response
) -> TokenResponse:
    user_id = _pending_user(request, body.mfa_token)
    ip = request.client.host if request.client else None
    try:
        tokens = await _mfa(request).confirm_enrolment(user_id, body.code, ip)
    except _MFA_ERRORS as exc:
        raise _mfa_problem(exc) from None
    return _tokens(tokens, response)


@public.post("/auth/mfa/verify")
async def mfa_verify(body: StaffMfaCode, request: Request, response: Response) -> TokenResponse:
    user_id = _pending_user(request, body.mfa_token)
    ip = request.client.host if request.client else None
    try:
        tokens = await _mfa(request).verify(user_id, body.code, ip)
    except _MFA_ERRORS as exc:
        raise _mfa_problem(exc) from None
    return _tokens(tokens, response)


@public.post("/auth/mfa/recover")
async def mfa_recover(body: StaffMfaCode, request: Request, response: Response) -> TokenResponse:
    user_id = _pending_user(request, body.mfa_token)
    ip = request.client.host if request.client else None
    try:
        tokens = await _mfa(request).recover(user_id, body.code, ip)
    except _MFA_ERRORS as exc:
        raise _mfa_problem(exc) from None
    return _tokens(tokens, response)


@public.post("/auth/refresh")
async def refresh(
    request: Request,
    response: Response,
    token: Annotated[str | None, Cookie(alias=PLATFORM_COOKIE)] = None,
) -> TokenResponse:
    if not token:
        raise ProblemError("invalid-refresh", "Session expired, please log in again", 401)
    try:
        tokens = await _service(request).refresh(token)
    except PlatformAuthError:
        raise ProblemError(
            "invalid-refresh",
            "Session expired, please log in again",
            401,
            headers={"Set-Cookie": _expired_cookie()},
        ) from None
    return _tokens(tokens, response)


@public.post("/auth/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    token: Annotated[str | None, Cookie(alias=PLATFORM_COOKIE)] = None,
) -> None:
    await _service(request).logout(token)
    response.headers["Set-Cookie"] = _expired_cookie()


class StaffMe(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: str


@router.get("/me")
async def me(staff: CurrentStaff, request: Request) -> StaffMe:
    async with request.app.state.sessionmaker() as s, s.begin():
        user = await s.get(PlatformUser, staff.user_id)
    if user is None or not user.is_active:
        raise ProblemError("unauthenticated", "Authentication required", 401)
    return StaffMe(
        user_id=str(user.id), email=user.email, display_name=user.display_name, role=user.role.value
    )


# ------------------------------------------------------------------ companies
class CompanyRow(BaseModel):
    tenant_id: str
    slug: str
    name: str
    status: str
    residency_tier: str
    base_currency: str
    created_at: dt.datetime


class Companies(BaseModel):
    companies: list[CompanyRow]
    currencies: list[str]  # what the create form offers


@router.get("/tenants")
async def list_companies(staff: CurrentStaff, request: Request) -> Companies:
    """Names and statuses only (`platform_list_tenants()`, SECURITY DEFINER): never a
    tenant's invoices, customers or people."""
    async with request.app.state.sessionmaker() as s, s.begin():
        rows = (await s.execute(text("SELECT * FROM platform_list_tenants()"))).all()
    return Companies(
        companies=[
            CompanyRow(
                tenant_id=str(r.tenant_id),
                slug=r.slug,
                name=r.name,
                status=r.status,
                residency_tier=r.residency_tier,
                base_currency=r.base_currency,
                created_at=r.created_at,
            )
            for r in rows
        ],
        currencies=list(CURRENCIES),
    )


class CompanyBody(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: str = Field(min_length=2, max_length=63)
    base_currency: str = Field(default="AED", min_length=3, max_length=3)
    residency_tier: ResidencyTier = ResidencyTier.GLOBAL
    admin_name: str = Field(min_length=1, max_length=200)
    admin_email: str = Field(min_length=3, max_length=254)


class CompanyCreated(BaseModel):
    tenant_id: str
    slug: str
    name: str
    schedules: str  # "ok" | "pending" (the next schedules run makes them)
    invite: InviteOut


async def _schedules(request: Request) -> str:
    settings: Settings = request.app.state.settings
    if settings.workflows_backend is not WorkflowsBackend.TEMPORAL:
        return "pending"
    return "ok" if await update_schedules(settings, request.app.state.sessionmaker) else "pending"


async def _staff_name(request: Request, staff: Staff) -> str:
    async with request.app.state.sessionmaker() as s, s.begin():
        user = await s.get(PlatformUser, staff.user_id)
    return user.display_name if user is not None else "Cashflow Copilot"


@router.post("/tenants", status_code=201)
async def create(body: CompanyBody, staff: PlatformAdmin, request: Request) -> CompanyCreated:
    limiter, rules = request.app.state.rate_limiter, request.app.state.rate_rules
    await limiter.enforce(f"rl:platform:tenant:{staff.user_id}", rules.tenant_create)
    settings: Settings = request.app.state.settings
    try:
        created = await create_company(
            request.app.state.sessionmaker,
            NewCompany(
                name=body.name,
                slug=body.slug,
                base_currency=body.base_currency,
                residency_tier=body.residency_tier,
                admin_name=body.admin_name,
                admin_email=body.admin_email,
            ),
            actor_id=staff.user_id,
            invite_ttl=dt.timedelta(hours=settings.invite_ttl_hours),
            now=_now(request),
        )
    except CompanyError as exc:
        raise ProblemError(exc.code, exc.message, exc.status) from None
    invite = await deliver_invite(
        request,
        to=body.admin_email.strip().lower(),
        company=created.name,
        role="tenant_admin",
        inviter=await _staff_name(request, staff),
        issued=created.invite,
    )
    return CompanyCreated(
        tenant_id=str(created.tenant_id),
        slug=created.slug,
        name=created.name,
        schedules=await _schedules(request),
        invite=invite,
    )


@router.post("/tenants/{tenant_id}/first-admin-invite")
async def resend_first_admin(
    tenant_id: uuid.UUID, staff: PlatformAdmin, request: Request
) -> InviteOut:
    limiter, rules = request.app.state.rate_limiter, request.app.state.rate_rules
    await limiter.enforce(f"rl:platform:tenant:{staff.user_id}", rules.tenant_create)
    settings: Settings = request.app.state.settings
    try:
        company, email, issued = await resend_first_admin_invite(
            request.app.state.sessionmaker,
            tenant_id,
            actor_id=staff.user_id,
            invite_ttl=dt.timedelta(hours=settings.invite_ttl_hours),
            now=_now(request),
        )
    except CompanyError as exc:
        raise ProblemError(exc.code, exc.message, exc.status) from None
    return await deliver_invite(
        request,
        to=email,
        company=company,
        role="tenant_admin",
        inviter=await _staff_name(request, staff),
        issued=issued,
    )


# ------------------------------------------------------------------ staff (P3-22a)
class StaffMember(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: str
    is_active: bool
    mfa: Literal["enrolled", "not_enrolled", "locked"]
    mfa_enrolled_at: dt.datetime | None


class StaffList(BaseModel):
    staff: list[StaffMember]


_MFA_STATES: dict[str, Literal["enrolled", "not_enrolled", "locked"]] = {
    "enrolled": "enrolled",
    "not_enrolled": "not_enrolled",
    "locked": "locked",
}


@router.get("/staff")
async def list_staff(staff: PlatformAdmin, request: Request) -> StaffList:
    rows = await _mfa(request).staff()
    return StaffList(
        staff=[
            StaffMember(
                user_id=str(r.user_id),
                email=r.email,
                display_name=r.display_name,
                role=r.role,
                is_active=r.is_active,
                mfa=_MFA_STATES[r.mfa],
                mfa_enrolled_at=r.enrolled_at,
            )
            for r in rows
        ]
    )


class StaffMfaResetDone(BaseModel):
    was_enrolled: bool


@router.post("/staff/{user_id}/mfa-reset")
async def reset_staff_mfa(
    user_id: uuid.UUID, staff: PlatformAdmin, request: Request
) -> StaffMfaResetDone:
    try:
        was = await _mfa(request).reset(staff.user_id, user_id)
    except StaffNotFoundError:
        raise ProblemError("not-found", "No such staff member", 404) from None
    except MfaStateError as exc:
        raise ProblemError(
            exc.code, exc.message, 409, detail="Another platform admin must reset it."
        ) from None
    return StaffMfaResetDone(was_enrolled=was)
