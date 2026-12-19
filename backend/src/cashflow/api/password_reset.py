"""Password reset by e-mail (6.6d, ADR-043 amendment): the public endpoints.

    POST /api/v1/password-reset/request    {tenant, email}  -> 202, always the same body
    POST /api/v1/password-reset/inspect    {token}          -> the e-mail + company, or 410
    POST /api/v1/password-reset/complete   {token, password} -> 200 (sign in afterwards)
    POST /api/v1/platform/password-reset/request   {email}   -> 202, always the same body
    POST /api/v1/platform/password-reset/inspect   {token}
    POST /api/v1/platform/password-reset/complete  {token, password}

Not under `/api/v1/auth` (or `/api/v1/platform/auth`): the refresh cookies' paths, so these
requests never carry a session cookie. `request` does only the per-IP limit (A10) before it
answers; everything that depends on the account runs after the response, in a background
task (`auth/reset.py`), so neither the body nor the time tells whether the e-mail exists.
Every unusable link gets one 410 `reset-invalid` (the reason goes to the log). A5 applies to
all of them as to every anonymous route.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, Field, SecretStr

from cashflow.api.deps import anonymous_rate_limit
from cashflow.api.fields import TrimmedStr
from cashflow.api.problems import ProblemError
from cashflow.auth.login_limits import client_key
from cashflow.auth.passwords import WeakPasswordError
from cashflow.auth.reset import GENERIC_ANSWER, PasswordResetService, ResetInvalidError

log = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/v1/password-reset",
    tags=["password-reset"],
    dependencies=[Depends(anonymous_rate_limit)],
)
platform_router = APIRouter(
    prefix="/api/v1/platform/password-reset",
    tags=["platform"],
    dependencies=[Depends(anonymous_rate_limit)],
)


class TenantResetRequest(BaseModel):
    tenant: str = Field(min_length=2, max_length=63, description="Company code (tenant slug)")
    email: str = Field(min_length=3, max_length=254)


class PlatformResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class ResetAccepted(BaseModel):
    message: str = GENERIC_ANSWER


class TokenBody(BaseModel):
    token: TrimmedStr = Field(min_length=20, max_length=200)


class CompleteBody(TokenBody):
    password: SecretStr = Field(min_length=1, max_length=1024)


class ResetDetails(BaseModel):
    email: str
    where: str


class ResetDone(BaseModel):
    done: bool = True


def service(request: Request) -> PasswordResetService:
    found: PasswordResetService = request.app.state.password_resets
    return found


async def ip_limit(request: Request) -> None:
    """A10: 20 requests an hour per IP. A 429 here says nothing about any account."""
    limiter, rules = request.app.state.rate_limiter, request.app.state.rate_rules
    ip = client_key(request.client.host if request.client else None)
    await limiter.enforce(f"rl:reset-ip:{ip}", rules.reset_ip)


async def run_quietly(work: Callable[[], Awaitable[str]]) -> None:
    """The background half: its outcome goes to the log only, never to the requester."""
    try:
        outcome = await work()
    except Exception:
        log.exception("password reset request failed")
        return
    log.info("password reset request handled", extra={"outcome": outcome})


def _invalid(exc: ResetInvalidError) -> ProblemError:
    log.info("password reset link refused", extra={"reason": exc.reason})
    return ProblemError(
        "reset-invalid",
        "This reset link can't be used",
        410,
        detail="It may have expired (30 minutes), been used, or been replaced by a newer "
        "one. Ask for a new link on the sign-in page.",
    )


def _weak(exc: WeakPasswordError) -> ProblemError:
    return ProblemError("weak-password", "Choose a longer password", 422, detail=str(exc))


# ------------------------------------------------------------------ tenant users
@router.post("/request", status_code=202)
async def request_reset(
    body: TenantResetRequest, request: Request, background: BackgroundTasks
) -> ResetAccepted:
    await ip_limit(request)
    svc = service(request)
    tenant, email = body.tenant, body.email
    background.add_task(run_quietly, lambda: svc.request(tenant, email))
    return ResetAccepted()


@router.post("/inspect")
async def inspect(body: TokenBody, request: Request) -> ResetDetails:
    try:
        view = await service(request).inspect(body.token)
    except ResetInvalidError as exc:
        raise _invalid(exc) from None
    return ResetDetails(email=view.email, where=view.where)


@router.post("/complete")
async def complete(body: CompleteBody, request: Request) -> ResetDone:
    try:
        await service(request).complete(body.token, body.password.get_secret_value())
    except WeakPasswordError as exc:
        raise _weak(exc) from None
    except ResetInvalidError as exc:
        raise _invalid(exc) from None
    return ResetDone()


# ------------------------------------------------------------------ platform staff
@platform_router.post("/request", status_code=202)
async def request_platform_reset(
    body: PlatformResetRequest, request: Request, background: BackgroundTasks
) -> ResetAccepted:
    await ip_limit(request)
    svc = service(request)
    email = body.email
    background.add_task(run_quietly, lambda: svc.request_platform(email))
    return ResetAccepted()


@platform_router.post("/inspect")
async def inspect_platform(body: TokenBody, request: Request) -> ResetDetails:
    try:
        view = await service(request).inspect_platform(body.token)
    except ResetInvalidError as exc:
        raise _invalid(exc) from None
    return ResetDetails(email=view.email, where=view.where)


@platform_router.post("/complete")
async def complete_platform(body: CompleteBody, request: Request) -> ResetDone:
    try:
        await service(request).complete_platform(body.token, body.password.get_secret_value())
    except WeakPasswordError as exc:
        raise _weak(exc) from None
    except ResetInvalidError as exc:
        raise _invalid(exc) from None
    return ResetDone()
