"""Invitations (6.6c, ADR-043): single use, expiring, only the token's hash stored.

    issue_invite     (tenant transaction) the user row (no password yet) + a new invitation;
                     a pending one of the same person is revoked first (a resend)
    revoke_pending   the person's pending invitations end; a person who never joined is
                     deactivated too, so neither the old link nor a first SSO login works
    find_invite      pre-tenant: token -> (invitation, tenant) via auth_find_invite()
    redeem_invite    (tenant transaction) checks it is still valid and sets the password
    mark_accepted    an SSO first login (2.7) accepts the person's pending invitation

The token: 32 random bytes (`secrets.token_urlsafe(32)`, 256 bits), stored as SHA-256 like a
refresh token. The link `<PUBLIC_WEB_URL>/invite#token=...` puts it in the URL FRAGMENT,
which a browser never sends to a server: it can't end up in CloudFront, ALB or nginx logs.
Expiry: 72 hours by default (`INVITE_TTL_HOURS`, 1-168). ADR-043 has the reasoning: shorter
than GitHub's 7-day organisation invitations because our link sets the password itself.
"""

from __future__ import annotations

import datetime as dt
import re
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.auth.tokens import hash_refresh_token
from cashflow.db.enums import ActorType, Role
from cashflow.db.models.access import SsoIdentity, Tenant, TenantSsoConfig, User, UserInvite
from cashflow.tenancy.context import tenant_transaction

EMAIL = re.compile(
    r"^[^@\s]{1,64}@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
)
INVITE_PATH = "/invite#token="


class InviteError(Exception):
    """A refused invitation request. `code` is the problem slug; `message` is for people."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class InviteInvalidError(Exception):
    """The link can't be used: unknown, expired, used or revoked (one answer to the browser)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def clean_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 254 or not EMAIL.match(email):
        raise InviteError("invalid-email", "Not a valid e-mail address", 422)
    return email


def invite_link(public_url: str, token: str) -> str:
    return public_url.rstrip("/") + INVITE_PATH + token


@dataclass(frozen=True, slots=True)
class Issued:
    user_id: uuid.UUID
    invite_id: uuid.UUID
    token: str  # shown once (mailed or copied), never stored
    expires_at: dt.datetime


async def has_joined(s: AsyncSession, user: User) -> bool:
    """Has this person ever been able to sign in (a password, an SSO account, a login)?"""
    if user.password_hash is not None or user.last_login_at is not None:
        return True
    linked = await s.scalar(select(SsoIdentity.id).where(SsoIdentity.user_id == user.id).limit(1))
    return linked is not None


async def issue_invite(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    email: str,
    role: Role,
    display_name: str | None,
    inviter_type: ActorType,
    inviter_id: uuid.UUID | None,
    ttl: dt.timedelta,
    now: dt.datetime,
    resend: bool = False,
) -> Issued:
    """Inside the tenant's transaction. A new person: a user row with no password (active,
    so an invited SSO user can link at first login, 2.7) + the invitation. `resend`: the same
    person who has not joined yet gets a new link (the old one is revoked)."""
    email = clean_email(email)
    user = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        user = User(
            tenant_id=tenant_id,
            email=email,
            display_name=(display_name or "").strip()[:200] or email,
            role=role,
            password_hash=None,
        )
        s.add(user)
        await s.flush()
    else:
        if await has_joined(s, user):
            raise InviteError("user-exists", "This person already has an account here")
        pending = await s.scalar(
            select(UserInvite.id)
            .where(
                UserInvite.user_id == user.id,
                UserInvite.accepted_at.is_(None),
                UserInvite.revoked_at.is_(None),
                UserInvite.expires_at > now,
            )
            .limit(1)
        )
        if pending is not None and not resend:
            raise InviteError("invite-pending", "This person is already invited: resend it")
        await revoke_pending(s, user, now, deactivate=False)
        user.role, user.is_active = role, True
        if display_name and display_name.strip():
            user.display_name = display_name.strip()[:200]
    token = secrets.token_urlsafe(32)
    invite = UserInvite(
        tenant_id=tenant_id,
        user_id=user.id,
        token_hash=hash_refresh_token(token),
        invited_by_type=inviter_type,
        invited_by=inviter_id,
        expires_at=now + ttl,
    )
    s.add(invite)
    await s.flush()
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=inviter_type,
        actor_id=inviter_id,
        action="user.invite_resent" if resend else "user.invited",
        subject_type="user",
        subject_id=user.id,
        details={
            "role": role.value,
            "invite_id": str(invite.id),
            "expires_at": invite.expires_at.isoformat(),
        },
    )
    return Issued(user.id, invite.id, token, invite.expires_at)


async def revoke_pending(
    s: AsyncSession, user: User, now: dt.datetime, *, deactivate: bool = True
) -> int:
    """End the person's pending invitations. `deactivate`: someone who never joined is also
    switched off, so the old link is dead AND a first SSO login is refused (2.7 needs an
    active invited user)."""
    result = await s.execute(
        update(UserInvite)
        .where(
            UserInvite.user_id == user.id,
            UserInvite.accepted_at.is_(None),
            UserInvite.revoked_at.is_(None),
        )
        .values(revoked_at=now)
        .returning(UserInvite.id)
    )
    count = len(result.all())
    if deactivate and not await has_joined(s, user):
        user.is_active = False
    return count


@dataclass(frozen=True, slots=True)
class InviteRef:
    invite_id: uuid.UUID
    tenant_id: uuid.UUID


async def find_invite(sm: async_sessionmaker[AsyncSession], token: str) -> InviteRef | None:
    """Pre-tenant (BLUEPRINT 4.3): the invitation's id and tenant, for an active tenant."""
    if not token or len(token) > 200:
        return None
    async with sm() as s, s.begin():
        row = (
            await s.execute(
                text("SELECT invite_id, tenant_id FROM auth_find_invite(:h)"),
                {"h": hash_refresh_token(token)},
            )
        ).one_or_none()
    return None if row is None else InviteRef(row.invite_id, row.tenant_id)


def invalid_reason(invite: UserInvite, now: dt.datetime) -> str | None:
    if invite.accepted_at is not None:
        return "used"
    if invite.revoked_at is not None:
        return "revoked"
    if invite.expires_at <= now:
        return "expired"
    return None


async def redeem_invite(
    s: AsyncSession, ref: InviteRef, password_hash: str | None, now: dt.datetime
) -> User:
    """Inside the tenant's transaction: lock the invitation, check it, mark it used, set the
    password (None: the person will sign in with SSO). Raises InviteInvalidError."""
    invite = (
        await s.execute(select(UserInvite).where(UserInvite.id == ref.invite_id).with_for_update())
    ).scalar_one_or_none()
    if invite is None:
        raise InviteInvalidError("unknown")
    reason = invalid_reason(invite, now)
    if reason is not None:
        raise InviteInvalidError(reason)
    user = await s.get(User, invite.user_id)
    if user is None or not user.is_active:
        raise InviteInvalidError("revoked")
    invite.accepted_at = now
    if password_hash is not None:
        user.password_hash = password_hash
    user.locked_at = None
    await audit.append(
        s,
        tenant_id=ref.tenant_id,
        actor_type=ActorType.USER,
        actor_id=user.id,
        action="user.invite_accepted",
        subject_type="user",
        subject_id=user.id,
        details={"invite_id": str(invite.id), "method": "password" if password_hash else "sso"},
    )
    return user


async def mark_accepted(s: AsyncSession, user_id: uuid.UUID, now: dt.datetime) -> None:
    """An invited person's first SSO login (2.7) uses up their pending invitation."""
    await s.execute(
        update(UserInvite)
        .where(
            UserInvite.user_id == user_id,
            UserInvite.accepted_at.is_(None),
            UserInvite.revoked_at.is_(None),
        )
        .values(accepted_at=now)
    )


@dataclass(frozen=True, slots=True)
class InviteView:
    """What the accept page shows (only for a still-valid invitation)."""

    company_name: str
    company_slug: str
    email: str
    display_name: str
    role: Role
    expires_at: dt.datetime
    sso_providers: tuple[str, ...]  # the company's SSO (entra / google), if any


async def describe_invite(
    sm: async_sessionmaker[AsyncSession], token: str, now: dt.datetime
) -> InviteView:
    """Raises InviteInvalidError (the browser learns only that the link can't be used)."""
    ref = await find_invite(sm, token)
    if ref is None:
        raise InviteInvalidError("unknown")
    async with tenant_transaction(sm, ref.tenant_id) as s:
        invite = await s.get(UserInvite, ref.invite_id)
        if invite is None:
            raise InviteInvalidError("unknown")
        reason = invalid_reason(invite, now)
        if reason is not None:
            raise InviteInvalidError(reason)
        user = await s.get(User, invite.user_id)
        tenant = await s.get(Tenant, ref.tenant_id)
        if user is None or tenant is None or not user.is_active:
            raise InviteInvalidError("revoked")
        providers = (
            await s.scalars(select(TenantSsoConfig.provider).order_by(TenantSsoConfig.provider))
        ).all()
        return InviteView(
            tenant.name,
            tenant.slug,
            user.email,
            user.display_name,
            user.role,
            invite.expires_at,
            tuple(p.value for p in providers),
        )
