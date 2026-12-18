"""Settings -> Users (6.6c, ADR-043): a tenant admin manages the company's people.

    GET   /api/v1/users                         the people: active / invited / deactivated
    POST  /api/v1/users/invite                  {email, role, display_name?} (A7: 20 / hour)
    POST  /api/v1/users/{id}/resend-invite      a new link (the old one stops working)
    POST  /api/v1/users/{id}/revoke-invite      the pending link stops working; a person who
                                                never joined is deactivated
    PATCH /api/v1/users/{id}                    {role?, is_active?}: change the role,
                                                deactivate / reactivate (also unlocks L3)
    POST  /api/v1/users/{id}/send-reset-link    6.6d: e-mail an active person a password-
                                                reset link (never shown to the admin)

All `manage_tenant` (tenant_admin), checked here; RLS keeps every query in the caller's
tenant (another tenant's user id is a plain 404). Only tenant roles exist in `Role`, so a
tenant admin can't create staff. A role change or a deactivation ends the person's sessions
at once: their refresh tokens and MCP grants are revoked (`revoke_user_sessions`); the access
token they hold lives at most 15 minutes. **Self-lockout guard:** the company's last active
tenant admin can't be demoted or deactivated (409 `last-admin`), by themselves or anyone.
Every change is audited (`user.invited`, `user.invite_resent`, `user.invite_revoked`,
`user.role_changed`, `user.deactivated`, `user.reactivated`) in the same transaction.

Invitations are e-mailed only to the exact address typed here, and a repeat for someone
already invited is a 409 (`invite-pending`: no second e-mail), which also makes a retried
click harmless without an Idempotency-Key.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.invites import InviteOut, deliver_invite
from cashflow.api.password_reset import ip_limit
from cashflow.api.problems import ProblemError
from cashflow.audit import log as audit
from cashflow.auth.permissions import Permission
from cashflow.auth.reset import ResetRefusedError
from cashflow.auth.service import revoke_user_sessions
from cashflow.db.enums import ActorType, Role
from cashflow.db.models.access import SsoIdentity, Tenant, User, UserInvite
from cashflow.onboarding.invites import (
    InviteError,
    clean_email,
    has_joined,
    issue_invite,
    revoke_pending,
)

router = APIRouter(prefix="/api/v1/users", tags=["users"])
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]


class UserRow(BaseModel):
    user_id: str
    email: str
    display_name: str
    role: str
    status: str  # active | invited | invite_expired | deactivated | locked
    last_login_at: dt.datetime | None
    invite_expires_at: dt.datetime | None
    is_me: bool


class UsersOut(BaseModel):
    users: list[UserRow]
    roles: list[str]  # what an admin may give


class InviteBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    role: Role
    display_name: str | None = Field(default=None, max_length=200)


class UserPatch(BaseModel):
    role: Role | None = None
    is_active: bool | None = None


def _now(request: Request) -> dt.datetime:
    now: dt.datetime | None = getattr(request.app.state, "now", None)
    return now or dt.datetime.now(dt.UTC)


async def _rows(s: AsyncSession, me: uuid.UUID, now: dt.datetime) -> list[UserRow]:
    users = (await s.scalars(select(User).order_by(User.created_at, User.email))).all()
    latest = {
        r.user_id: r
        for r in (
            await s.scalars(
                select(UserInvite)
                .where(UserInvite.accepted_at.is_(None), UserInvite.revoked_at.is_(None))
                .order_by(UserInvite.created_at)
            )
        ).all()
    }
    out = []
    for u in users:
        pending = latest.get(u.id)
        if not u.is_active:
            status = "deactivated"
        elif u.locked_at is not None:
            status = "locked"
        elif pending is not None and not await has_joined(s, u):
            status = "invited" if pending.expires_at > now else "invite_expired"
        else:
            status = "active"
        out.append(
            UserRow(
                user_id=str(u.id),
                email=u.email,
                display_name=u.display_name,
                role=u.role.value,
                status=status,
                last_login_at=u.last_login_at,
                invite_expires_at=pending.expires_at if pending is not None else None,
                is_me=u.id == me,
            )
        )
    return out


@router.get("")
async def list_users(principal: Admin, session: TenantSession, request: Request) -> UsersOut:
    return UsersOut(
        users=await _rows(session, principal.user_id, _now(request)),
        roles=[r.value for r in Role],
    )


async def _inviter(s: AsyncSession, principal: Principal) -> tuple[str, str]:
    """(company name, inviter's display name) for the e-mail."""
    tenant = await s.get(Tenant, principal.tenant_id)
    me = await s.get(User, principal.user_id)
    return (tenant.name if tenant else "your company"), (me.display_name if me else "An admin")


async def _limit(request: Request, principal: Principal) -> None:
    limiter, rules = request.app.state.rate_limiter, request.app.state.rate_rules
    await limiter.enforce(f"t:{principal.tenant_id}:rl:invite", rules.invite)


@router.post("/invite", status_code=201)
async def invite(
    body: InviteBody, principal: Admin, session: TenantSession, request: Request
) -> InviteOut:
    await _limit(request, principal)
    settings = request.app.state.settings
    try:
        issued = await issue_invite(
            session,
            principal.tenant_id,
            email=body.email,
            role=body.role,
            display_name=body.display_name,
            inviter_type=ActorType.USER,
            inviter_id=principal.user_id,
            ttl=dt.timedelta(hours=settings.invite_ttl_hours),
            now=_now(request),
        )
    except InviteError as exc:
        raise ProblemError(exc.code, exc.message, exc.status) from None
    company, inviter = await _inviter(session, principal)
    return await deliver_invite(
        request,
        to=clean_email(body.email),
        company=company,
        role=body.role.value,
        inviter=inviter,
        issued=issued,
    )


async def _user(s: AsyncSession, user_id: uuid.UUID) -> User:
    user = (
        await s.execute(select(User).where(User.id == user_id).with_for_update())
    ).scalar_one_or_none()
    if user is None:
        raise ProblemError("not-found", "No such user", 404)
    return user


@router.post("/{user_id}/resend-invite")
async def resend(
    user_id: uuid.UUID, principal: Admin, session: TenantSession, request: Request
) -> InviteOut:
    await _limit(request, principal)
    user = await _user(session, user_id)
    settings = request.app.state.settings
    try:
        issued = await issue_invite(
            session,
            principal.tenant_id,
            email=user.email,
            role=user.role,
            display_name=None,
            inviter_type=ActorType.USER,
            inviter_id=principal.user_id,
            ttl=dt.timedelta(hours=settings.invite_ttl_hours),
            now=_now(request),
            resend=True,
        )
    except InviteError as exc:
        raise ProblemError(exc.code, exc.message, exc.status) from None
    company, inviter = await _inviter(session, principal)
    return await deliver_invite(
        request,
        to=user.email,
        company=company,
        role=user.role.value,
        inviter=inviter,
        issued=issued,
    )


class Done(BaseModel):
    ok: bool = True


@router.post("/{user_id}/revoke-invite")
async def revoke_invite(
    user_id: uuid.UUID, principal: Admin, session: TenantSession, request: Request
) -> Done:
    user = await _user(session, user_id)
    count = await revoke_pending(session, user, _now(request))
    if count == 0:
        raise ProblemError("no-pending-invite", "This person has no pending invitation", 409)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="user.invite_revoked",
        subject_type="user",
        subject_id=user.id,
        details={"revoked": count, "deactivated": not user.is_active},
    )
    return Done()


class ResetSent(BaseModel):
    mail_sent: bool
    # sent: a reset link; sso_only: the "sign in with your company's account" notice
    kind: str


@router.post("/{user_id}/send-reset-link")
async def send_reset_link(user_id: uuid.UUID, principal: Admin, request: Request) -> ResetSent:
    """6.6d: e-mail an active person of this company a password-reset link (or, for an
    SSO-only person, the sign-in notice). The link itself never comes back here: an admin
    who could read it could sign in as that person. A10 per IP and A11 per account (3 an
    hour) as the public "Forgot password?"; audited (`user.password_reset_requested`,
    requested_by admin)."""
    await ip_limit(request)
    try:
        outcome = await request.app.state.password_resets.admin_send(
            principal.tenant_id, user_id, principal.user_id
        )
    except ResetRefusedError as exc:
        raise ProblemError(exc.code, exc.message, exc.status) from None
    if outcome == "unknown":
        raise ProblemError("not-found", "No such user", 404)
    return ResetSent(
        mail_sent=outcome in ("sent", "sso_only"),
        kind="sso_only" if outcome.startswith("sso_only") else "reset",
    )


async def _active_admins(s: AsyncSession) -> int:
    """Active tenant admins who can actually sign in: an invited admin who never joined
    doesn't count (an unaccepted link must not let the real admin lock everyone out)."""
    can_sign_in = or_(
        User.password_hash.is_not(None),
        User.last_login_at.is_not(None),
        exists().where(SsoIdentity.user_id == User.id),
    )
    return int(
        await s.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == Role.TENANT_ADMIN, User.is_active.is_(True), can_sign_in)
        )
        or 0
    )


@router.patch("/{user_id}")
async def change(
    user_id: uuid.UUID, body: UserPatch, principal: Admin, session: TenantSession, request: Request
) -> UserRow:
    if body.role is None and body.is_active is None:
        raise ProblemError("nothing-to-change", "Give a role or is_active", 422)
    # One admin change at a time per tenant: two admins demoting each other at the same moment
    # must not both pass the last-admin check.
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"users:{principal.tenant_id}", 0)))
    )
    user = await _user(session, user_id)
    now = _now(request)
    loses_admin = (
        await has_joined(session, user)
        and user.role is Role.TENANT_ADMIN
        and user.is_active
        and (
            (body.role is not None and body.role is not Role.TENANT_ADMIN)
            or body.is_active is False
        )
    )
    if loses_admin and await _active_admins(session) <= 1:
        raise ProblemError(
            "last-admin",
            "The company needs at least one active tenant admin",
            409,
            detail="Make someone else a tenant admin first.",
        )
    if body.role is not None and body.role is not user.role:
        before, user.role = user.role, body.role
        await revoke_user_sessions(session, user.id, "role_changed", now)
        await audit.append(
            session,
            tenant_id=principal.tenant_id,
            actor_type=ActorType.USER,
            actor_id=principal.user_id,
            action="user.role_changed",
            subject_type="user",
            subject_id=user.id,
            details={"before": before.value, "after": body.role.value},
        )
    if body.is_active is False and user.is_active:
        user.is_active = False
        await revoke_user_sessions(session, user.id, "user_disabled", now)
        await revoke_pending(session, user, now, deactivate=False)
        await audit.append(
            session,
            tenant_id=principal.tenant_id,
            actor_type=ActorType.USER,
            actor_id=principal.user_id,
            action="user.deactivated",
            subject_type="user",
            subject_id=user.id,
            details={"role": user.role.value},
        )
    elif body.is_active is True and (not user.is_active or user.locked_at is not None):
        was_locked = user.locked_at is not None
        user.is_active, user.locked_at = True, None
        await audit.append(
            session,
            tenant_id=principal.tenant_id,
            actor_type=ActorType.USER,
            actor_id=principal.user_id,
            action="user.reactivated",
            subject_type="user",
            subject_id=user.id,
            details={"role": user.role.value, "unlocked": was_locked},
        )
    await session.flush()
    rows = await _rows(session, principal.user_id, now)
    return next(r for r in rows if r.user_id == str(user.id))
