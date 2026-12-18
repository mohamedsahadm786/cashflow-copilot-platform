"""Password reset by e-mail (6.6d, ADR-043 amendment; BLUEPRINT 12.3).

Built to the OWASP Forgot Password Cheat Sheet and NIST SP 800-63B:

- **One answer for everyone.** "Forgot password?" always gets the same 202 and the same
  text, whether the account exists, is deactivated, signs in with SSO only, or was asked
  for too often. The work (lookup, token, e-mail) runs AFTER the response is sent (a
  FastAPI background task), so the response time does not depend on it either: the only
  work before the answer is the per-IP limit, identical for every e-mail.
- **The token:** 32 random bytes (`secrets.token_urlsafe(32)`), only its SHA-256 stored
  (as invitations and refresh tokens), **single use, 30 minutes** (`PASSWORD_RESET_TTL_
  MINUTES`); issuing a new one revokes the person's older ones. The link carries it in the
  URL fragment (`/reset-password#token=...`), never sent to a server or logged.
- **Limits:** A10 20 requests / hour per IP (a 429: it says nothing about any account), A11
  3 reset e-mails / hour per account (silently: the same 202; the key is a hash of the
  account, so Redis holds no address). A tenant admin's "Send reset link" counts against
  the same A11 and answers 429 there (the admin is signed in; nothing to hide from them).
- **No change until the link is used.** Requesting a reset changes nothing about the
  account (no lock, no password cleared): a stranger can't lock anyone out.
- **On success:** the new password (the 12.3 rules), the lockout cleared (`locked_at` and
  L3's Redis count), the link used up and the person's other links revoked, **every refresh
  token and MCP grant revoked** (reason `password_reset`), audited, and a "your password
  was changed" e-mail. The person is NOT signed in: they sign in with the new password (the
  cheat sheet: don't log the user in automatically).
- **SSO-only people** (no password) get an e-mail saying to sign in with their company's
  Microsoft / Google account; no link, no password is ever set for them by a reset.
- **Deactivated people:** no e-mail at all (audited).
- Platform staff: the same rules on `/platform` (`platform_password_resets`, the platform
  audit log, their own sessions revoked).

A send that fails (no mailer, mailbox not connected, the daily cap, Google refusing) is
logged and audited, never shown to the requester.
"""

from __future__ import annotations

import datetime as dt
import logging
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.auth.login_limits import LimiterUnavailableError, LoginLimiter, account_key
from cashflow.auth.lookups import find_local_user, find_password_reset
from cashflow.auth.passwords import hash_password
from cashflow.auth.service import revoke_user_sessions
from cashflow.auth.tokens import hash_refresh_token
from cashflow.db.enums import ActorType
from cashflow.db.models.access import PasswordReset, Tenant, User
from cashflow.db.models.platform import (
    PlatformPasswordReset,
    PlatformRefreshToken,
    PlatformUser,
)
from cashflow.onboarding.mailer import (
    Mail,
    PlatformMailer,
    password_changed_mail,
    reset_mail,
    sso_only_mail,
)
from cashflow.platform.audit import platform_audit
from cashflow.platform.service import PLATFORM_SLUG
from cashflow.ratelimit import RateLimiter, Rule
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

RESET_PATH = "/reset-password#token="
PLATFORM_RESET_PATH = "/platform/reset-password#token="
PLATFORM_WHERE = "the Cashflow Copilot platform console"
GENERIC_ANSWER = (
    "If this e-mail has an account, we've sent a link to reset its password. "
    "It works once, for 30 minutes. Check your inbox (and spam)."
)


class ResetInvalidError(Exception):
    """The link can't be used: unknown, expired, used, revoked, or its person deactivated
    (one answer to the browser; the reason goes to the log)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ResetRefusedError(Exception):
    """A tenant admin's "Send reset link" that can't be done (the code is the problem slug)."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True, slots=True)
class ResetView:
    """What the reset page shows for a still-valid link."""

    email: str
    where: str  # the company's name, or the platform console


def reset_link(public_url: str, token: str, *, platform: bool = False) -> str:
    return public_url.rstrip("/") + (PLATFORM_RESET_PATH if platform else RESET_PATH) + token


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _invalid_reason(
    used_at: dt.datetime | None,
    revoked_at: dt.datetime | None,
    expires_at: dt.datetime,
    now: dt.datetime,
) -> str | None:
    if used_at is not None:
        return "used"
    if revoked_at is not None:
        return "revoked"
    if expires_at <= now:
        return "expired"
    return None


class PasswordResetService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        mailer: Callable[[], PlatformMailer],
        rate_limiter: RateLimiter,
        account_rule: Rule,
        login_limiter: LoginLimiter | None,
        *,
        public_url: str,
        ttl: dt.timedelta,
        clock: Callable[[], dt.datetime] = utc_now,
    ) -> None:
        self._sm, self._mailer = sessionmaker, mailer
        self._rate, self._rule, self._login = rate_limiter, account_rule, login_limiter
        self._public, self._ttl, self._clock = public_url, ttl, clock

    @property
    def minutes(self) -> int:
        return int(self._ttl.total_seconds() // 60)

    async def _account_allowed(self, account: str) -> bool:
        """A11. Fails open with Redis down (the 6.6c API-limit rule): a reset can't be
        misused to guess anything, the worst case is extra e-mails to the account's owner."""
        decision = await self._rate.hit(f"rl:reset-acct:{account}", self._rule)
        return decision is None or decision.allowed

    async def _send(self, mail: Mail) -> bool:
        try:
            return await self._mailer().send(mail)
        except Exception as exc:  # a mailer must never break the flow
            log.warning("platform mail raised", extra={"why": type(exc).__name__})
            return False

    async def _clear_l3(self, slug: str, email: str) -> None:
        if self._login is None:
            return
        try:
            await self._login.clear_account(account_key(slug, email))
        except LimiterUnavailableError:
            log.warning("password reset: the L3 failure count could not be cleared")

    # ================================================================ tenant users
    async def request(self, tenant_slug: str, email: str) -> str:
        """ "Forgot password?" (run in the background). The outcome is for logs and tests
        only, never for the requester: sent | sso_only | unknown | inactive | rate_limited
        | not_sent."""
        slug, email = tenant_slug.strip().lower(), email.strip().lower()
        if not await self._account_allowed(account_key(slug, email)):
            log.info("password reset: account limit (A11)")
            return "rate_limited"
        user = await find_local_user(self._sm, slug, email)
        if user is None:
            log.info("password reset for an unknown account")
            return "unknown"
        return await self._issue_and_mail(user.tenant_id, user.user_id, requested_by=None)

    async def admin_send(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, admin_id: uuid.UUID
    ) -> str:
        """Settings -> Users -> "Send reset link" (tenant_admin). Raises ResetRefusedError
        for a deactivated person, RateLimitedError (A11) past 3 an hour."""
        async with tenant_transaction(self._sm, tenant_id) as s:
            user = await s.get(User, user_id)
            tenant = await s.get(Tenant, tenant_id)
            if user is None or tenant is None:
                raise ResetRefusedError("not-found", "No such user", 404)
            if not user.is_active:
                raise ResetRefusedError(
                    "user-inactive", "This person is deactivated: reactivate them first"
                )
            account = account_key(tenant.slug, user.email)
        await self._rate.enforce(f"rl:reset-acct:{account}", self._rule)
        return await self._issue_and_mail(tenant_id, user_id, requested_by=admin_id)

    async def _issue_and_mail(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, *, requested_by: uuid.UUID | None
    ) -> str:
        now = self._clock()
        actor_type = ActorType.SYSTEM if requested_by is None else ActorType.USER
        by = "self" if requested_by is None else "admin"
        async with tenant_transaction(self._sm, tenant_id) as s:
            user = (
                await s.execute(select(User).where(User.id == user_id).with_for_update())
            ).scalar_one_or_none()
            tenant = await s.get(Tenant, tenant_id)
            if user is None or tenant is None:
                return "unknown"

            async def audit_it(result: str, **extra: str) -> None:
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=actor_type,
                    actor_id=requested_by,
                    action="user.password_reset_requested",
                    subject_type="user",
                    subject_id=user_id,
                    details={"result": result, "requested_by": by} | extra,
                )

            if not user.is_active:
                await audit_it("refused_inactive")
                return "inactive"
            if user.password_hash is None:
                await audit_it("sso_only_notice")
                mail = sso_only_mail(user.email, tenant.name)
                outcome = "sso_only"
            else:
                await _revoke_outstanding(s, user.id, now)
                token = secrets.token_urlsafe(32)
                reset = PasswordReset(
                    tenant_id=tenant_id,
                    user_id=user.id,
                    token_hash=hash_refresh_token(token),
                    requested_by=requested_by,
                    expires_at=now + self._ttl,
                )
                s.add(reset)
                await s.flush()
                await audit_it(
                    "link_issued",
                    reset_id=str(reset.id),
                    expires_at=reset.expires_at.isoformat(),
                )
                mail = reset_mail(
                    user.email, tenant.name, reset_link(self._public, token), self.minutes
                )
                outcome = "sent"
        if await self._send(mail):
            return outcome
        async with tenant_transaction(self._sm, tenant_id) as s:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="user.password_reset_mail_failed",
                subject_type="user",
                subject_id=user_id,
                details={"kind": mail.kind, "requested_by": by},
            )
        log.warning("password reset e-mail not sent", extra={"tenant_id": str(tenant_id)})
        return "not_sent" if outcome == "sent" else "sso_only_not_sent"

    async def inspect(self, token: str) -> ResetView:
        ref = await find_password_reset(self._sm, hash_refresh_token(token))
        if ref is None:
            raise ResetInvalidError("unknown")
        async with tenant_transaction(self._sm, ref.tenant_id) as s:
            reset = await s.get(PasswordReset, ref.reset_id)
            if reset is None:
                raise ResetInvalidError("unknown")
            reason = _invalid_reason(
                reset.used_at, reset.revoked_at, reset.expires_at, self._clock()
            )
            if reason is not None:
                raise ResetInvalidError(reason)
            user = await s.get(User, reset.user_id)
            tenant = await s.get(Tenant, ref.tenant_id)
            if user is None or tenant is None or not user.is_active:
                raise ResetInvalidError("inactive")
            return ResetView(user.email, tenant.name)

    async def complete(self, token: str, password: str) -> None:
        """Set the new password with a valid link. Raises WeakPasswordError (before anything
        is looked up) or ResetInvalidError."""
        password_hash = hash_password(password)
        ref = await find_password_reset(self._sm, hash_refresh_token(token))
        if ref is None:
            raise ResetInvalidError("unknown")
        now = self._clock()
        async with tenant_transaction(self._sm, ref.tenant_id) as s:
            reset = (
                await s.execute(
                    select(PasswordReset).where(PasswordReset.id == ref.reset_id).with_for_update()
                )
            ).scalar_one_or_none()
            if reset is None:
                raise ResetInvalidError("unknown")
            reason = _invalid_reason(reset.used_at, reset.revoked_at, reset.expires_at, now)
            if reason is not None:
                raise ResetInvalidError(reason)
            user = (
                await s.execute(select(User).where(User.id == reset.user_id).with_for_update())
            ).scalar_one_or_none()
            tenant = await s.get(Tenant, ref.tenant_id)
            if user is None or tenant is None or not user.is_active:
                raise ResetInvalidError("inactive")
            if user.password_hash is None:
                raise ResetInvalidError("sso_only")  # never set a password for SSO-only
            was_locked = user.locked_at is not None
            reset.used_at = now
            user.password_hash, user.locked_at = password_hash, None
            await s.flush()  # this link is used before the others are revoked
            await _revoke_outstanding(s, user.id, now)
            await revoke_user_sessions(s, user.id, "password_reset", now)
            await audit.append(
                s,
                tenant_id=ref.tenant_id,
                actor_type=ActorType.USER,
                actor_id=user.id,
                action="user.password_reset",
                subject_type="user",
                subject_id=user.id,
                details={
                    "reset_id": str(reset.id),
                    "unlocked": was_locked,
                    "sessions_revoked": True,
                },
            )
            email, name, slug = user.email, tenant.name, tenant.slug
        await self._clear_l3(slug, email)
        await self._send(password_changed_mail(email, name, now))

    # ================================================================ platform staff
    async def request_platform(self, email: str) -> str:
        email = email.strip().lower()
        if not await self._account_allowed(account_key(PLATFORM_SLUG, email)):
            log.info("platform password reset: account limit (A11)")
            return "rate_limited"
        now = self._clock()
        async with self._sm() as s, s.begin():
            user = (
                await s.execute(
                    select(PlatformUser).where(PlatformUser.email == email).with_for_update()
                )
            ).scalar_one_or_none()
            if user is None:
                log.info("platform password reset for an unknown account")
                return "unknown"
            if not user.is_active:
                await platform_audit(
                    s,
                    actor_id=None,
                    action="platform.password_reset_requested",
                    subject_type="platform_user",
                    subject_id=user.id,
                    details={"result": "refused_inactive"},
                )
                return "inactive"
            await s.execute(
                update(PlatformPasswordReset)
                .where(
                    PlatformPasswordReset.platform_user_id == user.id,
                    PlatformPasswordReset.used_at.is_(None),
                    PlatformPasswordReset.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            token = secrets.token_urlsafe(32)
            reset = PlatformPasswordReset(
                platform_user_id=user.id,
                token_hash=hash_refresh_token(token),
                expires_at=now + self._ttl,
            )
            s.add(reset)
            await s.flush()
            await platform_audit(
                s,
                actor_id=None,
                action="platform.password_reset_requested",
                subject_type="platform_user",
                subject_id=user.id,
                details={"result": "link_issued", "reset_id": str(reset.id)},
            )
            user_id = user.id
        link = reset_link(self._public, token, platform=True)
        if await self._send(reset_mail(email, PLATFORM_WHERE, link, self.minutes)):
            return "sent"
        async with self._sm() as s, s.begin():
            await platform_audit(
                s,
                actor_id=None,
                action="platform.password_reset_mail_failed",
                subject_type="platform_user",
                subject_id=user_id,
            )
        log.warning("platform password reset e-mail not sent")
        return "not_sent"

    async def _platform_reset(self, s: AsyncSession, token: str) -> PlatformPasswordReset:
        reset = (
            await s.execute(
                select(PlatformPasswordReset)
                .where(PlatformPasswordReset.token_hash == hash_refresh_token(token))
                .with_for_update()
            )
        ).scalar_one_or_none()
        if reset is None:
            raise ResetInvalidError("unknown")
        reason = _invalid_reason(reset.used_at, reset.revoked_at, reset.expires_at, self._clock())
        if reason is not None:
            raise ResetInvalidError(reason)
        return reset

    async def inspect_platform(self, token: str) -> ResetView:
        async with self._sm() as s, s.begin():
            reset = await self._platform_reset(s, token)
            user = await s.get(PlatformUser, reset.platform_user_id)
            if user is None or not user.is_active:
                raise ResetInvalidError("inactive")
            return ResetView(user.email, PLATFORM_WHERE)

    async def complete_platform(self, token: str, password: str) -> None:
        password_hash = hash_password(password)
        now = self._clock()
        async with self._sm() as s, s.begin():
            reset = await self._platform_reset(s, token)
            user = (
                await s.execute(
                    select(PlatformUser)
                    .where(PlatformUser.id == reset.platform_user_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if user is None or not user.is_active:
                raise ResetInvalidError("inactive")
            was_locked = user.locked_at is not None
            reset.used_at = now
            user.password_hash, user.locked_at = password_hash, None
            await s.execute(
                update(PlatformPasswordReset)
                .where(
                    PlatformPasswordReset.platform_user_id == user.id,
                    PlatformPasswordReset.id != reset.id,
                    PlatformPasswordReset.used_at.is_(None),
                    PlatformPasswordReset.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            await s.execute(
                update(PlatformRefreshToken)
                .where(
                    PlatformRefreshToken.platform_user_id == user.id,
                    PlatformRefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            await platform_audit(
                s,
                actor_id=user.id,
                action="platform.password_reset",
                subject_type="platform_user",
                subject_id=user.id,
                details={"unlocked": was_locked, "sessions_revoked": True},
            )
            email = user.email
        await self._clear_l3(PLATFORM_SLUG, email)
        await self._send(password_changed_mail(email, PLATFORM_WHERE, now))


async def _revoke_outstanding(s: AsyncSession, user_id: uuid.UUID, now: dt.datetime) -> None:
    """Every unused, unrevoked link of the person ends (a new one was issued, or one used)."""
    await s.execute(
        update(PasswordReset)
        .where(
            PasswordReset.user_id == user_id,
            PasswordReset.used_at.is_(None),
            PasswordReset.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
