"""Accepting an invitation (6.6c, ADR-043): the public half of Settings -> Users.

    POST /api/v1/invites/inspect {token}            what the accept page shows (company,
                                                    e-mail, role, expiry, the company's SSO)
    POST /api/v1/invites/accept  {token, password}  set the password (12.3 rules) and sign in:
                                                    access token + the refresh cookie

The token travels in a POST body, never a URL: the e-mailed link carries it in the fragment
(`/invite#token=...`), which the page reads and posts. Every unusable link (unknown, expired,
used, revoked) gets the same 410 `invite-invalid` (the reason goes to the log, not the
browser). A5 per IP; the token is 256 random bits, so guessing is not a strategy.

`deliver_invite` is shared by the platform console and Settings -> Users: it e-mails the link
when a mailer is configured (`PLATFORM_MAILER`) and otherwise returns it for the UI to show,
labelled, so onboarding never blocks on e-mail.
"""

from __future__ import annotations

import datetime as dt
import logging

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, SecretStr

from cashflow.api.auth import TokenResponse, _token_response
from cashflow.api.deps import anonymous_rate_limit
from cashflow.api.fields import TrimmedStr
from cashflow.api.problems import ProblemError
from cashflow.auth.passwords import WeakPasswordError
from cashflow.auth.service import AuthService
from cashflow.onboarding.invites import InviteInvalidError, Issued, describe_invite, invite_link
from cashflow.onboarding.mailer import PlatformMailer, invitation_mail

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/invites", dependencies=[Depends(anonymous_rate_limit)])


class InviteOut(BaseModel):
    user_id: str
    email: str
    role: str
    expires_at: dt.datetime
    mail_sent: bool
    # Only when no e-mail went out: the link to hand over yourself (it works once).
    invite_link: str | None


async def deliver_invite(
    request: Request,
    *,
    to: str,
    company: str,
    role: str,
    inviter: str,
    issued: Issued,
) -> InviteOut:
    """E-mail the link to exactly the address the inviter typed, or return it to show."""
    link = invite_link(request.app.state.settings.public_web_url, issued.token)
    mailer: PlatformMailer = request.app.state.platform_mailer
    sent = False
    if mailer.sends:
        sent = await mailer.send(
            invitation_mail(to, company, role, inviter, link, issued.expires_at)
        )
    return InviteOut(
        user_id=str(issued.user_id),
        email=to,
        role=role,
        expires_at=issued.expires_at,
        mail_sent=sent,
        invite_link=None if sent else link,
    )


class TokenBody(BaseModel):
    token: TrimmedStr = Field(min_length=20, max_length=200)


class AcceptBody(TokenBody):
    password: SecretStr = Field(min_length=1, max_length=1024)


class SsoChoice(BaseModel):
    provider: str
    start_url: str  # our own SSO start, for this company


class InviteDetails(BaseModel):
    company_name: str
    company_slug: str
    email: str
    display_name: str
    role: str
    expires_at: dt.datetime
    sso: list[SsoChoice]


def _invalid(reason: str) -> ProblemError:
    log.info("invitation link refused", extra={"reason": reason})
    return ProblemError(
        "invite-invalid",
        "This invitation link can't be used",
        410,
        detail="It may have expired, been used or been withdrawn. Ask your admin for a new one.",
    )


def _now(request: Request) -> dt.datetime:
    now: dt.datetime | None = getattr(request.app.state, "now", None)
    return now or dt.datetime.now(dt.UTC)


@router.post("/inspect")
async def inspect(body: TokenBody, request: Request) -> InviteDetails:
    try:
        view = await describe_invite(request.app.state.sessionmaker, body.token, _now(request))
    except InviteInvalidError as exc:
        raise _invalid(exc.reason) from None
    return InviteDetails(
        company_name=view.company_name,
        company_slug=view.company_slug,
        email=view.email,
        display_name=view.display_name,
        role=view.role.value,
        expires_at=view.expires_at,
        sso=[
            SsoChoice(
                provider=p,
                start_url=f"/api/v1/auth/sso/{p}/start?tenant={view.company_slug}",
            )
            for p in view.sso_providers
        ],
    )


@router.post("/accept")
async def accept(body: AcceptBody, request: Request, response: Response) -> TokenResponse:
    service: AuthService = request.app.state.auth_service
    try:
        tokens = await service.accept_invite(body.token, body.password.get_secret_value())
    except WeakPasswordError as exc:
        raise ProblemError(
            "weak-password", "Choose a longer password", 422, detail=str(exc)
        ) from None
    except InviteInvalidError as exc:
        raise _invalid(exc.reason) from None
    return _token_response(tokens, response)
