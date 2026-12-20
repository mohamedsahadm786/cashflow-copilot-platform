"""Platform staff: the first admin's bootstrap, login, refresh and logout (6.6c, ADR-043).

**Bootstrap** (`POST /api/v1/platform/setup`): the very first platform admin is created with
a one-time setup token (`PLATFORM_BOOTSTRAP_TOKEN`, 32+ characters, Secrets Manager on EKS).
It works only while `platform_users` is empty (checked under an advisory lock, so two
parallel setups can't both win) and is refused for good afterwards, whatever token is sent.
Compared in constant time; every try is audited (`platform.bootstrap` / `_refused`).

**Login** is the tenant login's machinery (12.3): the same Argon2id hashes and password
rules, the same Redis limits L1-L3 (keyed `@platform` + email, a slug no tenant can have),
one answer for every failure. The access token has the `cashflow-platform` audience and no
tenant (`auth/tokens.py`); the refresh token rotates with reuse detection exactly as the
tenant users' (no grace period: staff sessions are rare and short). Every login, refusal of
a known account and logout is audited in `platform_audit_log`.

**P3-22a (ADR-045): a password alone never opens a session.** A correct password (and the
bootstrap) yields only an `MfaChallenge`: a 5-minute "MFA pending" token (audience
`cashflow-platform-mfa`) and the next step, `enrol` (no authenticator app yet) or `verify`.
`platform/mfa.py` checks the code, then calls `session_in` in the same transaction.
"""

from __future__ import annotations

import datetime as dt
import hmac
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.auth.login_limits import ACCOUNT_FAILURES, LoginLimiter, account_key, client_key
from cashflow.auth.passwords import hash_password, needs_rehash, verify_password
from cashflow.auth.tokens import (
    ACCESS_TOKEN_TTL,
    MFA_TOKEN_TTL,
    REFRESH_TOKEN_TTL,
    TokenIssuer,
    hash_refresh_token,
    new_refresh_token,
)
from cashflow.db.enums import PlatformRole
from cashflow.db.models.platform import PlatformRefreshToken, PlatformUser, PlatformUserMfa
from cashflow.platform.audit import platform_audit

log = logging.getLogger(__name__)
PLATFORM_SLUG = "@platform"  # the login limiter's "tenant": no tenant slug contains "@"


class PlatformAuthError(Exception):
    """Wrong email or password, inactive or locked: one answer for all."""


class SetupRefusedError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # "not_configured" | "already_done" | "bad_token"


@dataclass(frozen=True, slots=True)
class PlatformTokens:
    access_token: str
    refresh_token: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class MfaChallenge:
    """What a correct password gives (P3-22a): never a session, only the way to one."""

    mfa_token: str
    next_step: str  # "enrol" | "verify"
    expires_in: int


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class PlatformAuthService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        issuer: TokenIssuer,
        limiter: LoginLimiter,
        bootstrap_token: str | None,
        clock: Callable[[], dt.datetime] = utc_now,
    ) -> None:
        self._sm, self._issuer, self._limiter = sessionmaker, issuer, limiter
        self._bootstrap = bootstrap_token
        self._clock = clock

    # ------------------------------------------------------------- bootstrap
    async def needs_setup(self) -> bool:
        """True while no platform user exists AND a setup token is configured."""
        if not self._bootstrap:
            return False
        async with self._sm() as s, s.begin():
            count = await s.scalar(select(func.count()).select_from(PlatformUser))
        return not count

    async def bootstrap(
        self, token: str, email: str, display_name: str, password: str, ip: str | None
    ) -> uuid.UUID:
        """Create the first platform admin. Raises SetupRefusedError (audited) or
        WeakPasswordError (the 12.3 rules, before anything is written)."""
        email = email.strip().lower()
        password_hash = hash_password(password)  # raises WeakPasswordError first
        async with self._sm() as s, s.begin():
            await s.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('platform:setup', 0))")
            )
            reason: str | None = None
            if not self._bootstrap:
                reason = "not_configured"
            elif await s.scalar(select(func.count()).select_from(PlatformUser)):
                reason = "already_done"
            elif not hmac.compare_digest(token.encode(), self._bootstrap.encode()):
                reason = "bad_token"
            if reason is not None:
                await platform_audit(
                    s,
                    actor_id=None,
                    action="platform.bootstrap_refused",
                    subject_type="platform",
                    details={"reason": reason, "ip": client_key(ip)},
                )
            else:
                user = PlatformUser(
                    email=email,
                    display_name=display_name.strip() or email,
                    role=PlatformRole.PLATFORM_ADMIN,
                    password_hash=password_hash,
                )
                s.add(user)
                await s.flush()
                await platform_audit(
                    s,
                    actor_id=user.id,
                    action="platform.bootstrap",
                    subject_type="platform_user",
                    subject_id=user.id,
                    details={"email": email, "role": user.role.value, "ip": client_key(ip)},
                )
                user_id = user.id
        if reason is not None:
            log.warning("platform setup refused", extra={"reason": reason})
            raise SetupRefusedError(reason)
        log.info("first platform admin created")
        return user_id

    # ------------------------------------------------------------------ login
    async def login(self, email: str, password: str, ip: str | None) -> MfaChallenge:
        email = email.strip().lower()
        ip_key, account = client_key(ip), account_key(PLATFORM_SLUG, email)
        await self._limiter.check(ip_key, account)  # LoginLimitedError / LimiterUnavailable
        async with self._sm() as s, s.begin():
            user = (
                await s.execute(select(PlatformUser).where(PlatformUser.email == email))
            ).scalar_one_or_none()
        # Always one Argon2 check (a dummy hash for an unknown email): same time either way.
        right = verify_password(user.password_hash if user is not None else None, password)
        if user is None or not right:
            counts = await self._limiter.record_failure(ip_key, account)
            if user is not None:
                async with self._sm() as s, s.begin():
                    if counts.account >= ACCOUNT_FAILURES and user.locked_at is None:
                        await s.execute(
                            update(PlatformUser)
                            .where(PlatformUser.id == user.id)
                            .values(locked_at=self._clock())
                        )
                    await platform_audit(
                        s,
                        actor_id=None,
                        action="platform.login_failed",
                        subject_type="platform_user",
                        subject_id=user.id,
                        details={"ip": ip_key},
                    )
            raise PlatformAuthError
        if not user.is_active or user.locked_at is not None:
            raise PlatformAuthError
        await self._limiter.record_success(ip_key, account)
        if needs_rehash(user.password_hash):
            async with self._sm() as s, s.begin():
                await s.execute(
                    update(PlatformUser)
                    .where(PlatformUser.id == user.id)
                    .values(password_hash=hash_password(password))
                )
        return await self.challenge(user.id)

    async def challenge(self, user_id: uuid.UUID) -> MfaChallenge:
        """The MFA pending token after a correct password or the bootstrap (P3-22a)."""
        async with self._sm() as s, s.begin():
            enrolled = await s.scalar(
                select(PlatformUserMfa.enrolled_at).where(
                    PlatformUserMfa.platform_user_id == user_id
                )
            )
        token = self._issuer.issue_mfa_token(platform_user_id=user_id, now=self._clock())
        step = "verify" if enrolled is not None else "enrol"
        return MfaChallenge(token, step, int(MFA_TOKEN_TTL.total_seconds()))

    async def session_in(
        self, s: AsyncSession, user: PlatformUser, ip_key: str, mfa: str
    ) -> PlatformTokens:
        """A new session inside the caller's transaction (the MFA step that just passed):
        the refresh token row, `last_login_at` and the `platform.login` audit row.

        The session's times come from THIS service's clock, never the MFA service's: the
        MFA clock only places a code in its 30-second step. A token signed with another
        clock's `iat` would be refused by every verifier (PyJWT: iat in the future beyond
        the 30 s leeway is ImmatureSignatureError)."""
        now = self._clock()
        token, digest = new_refresh_token()
        await s.execute(
            update(PlatformUser).where(PlatformUser.id == user.id).values(last_login_at=now)
        )
        s.add(
            PlatformRefreshToken(
                platform_user_id=user.id,
                token_hash=digest,
                family_id=uuid.uuid4(),
                expires_at=now + REFRESH_TOKEN_TTL,
            )
        )
        await platform_audit(
            s,
            actor_id=user.id,
            action="platform.login",
            subject_type="platform_user",
            subject_id=user.id,
            details={"ip": ip_key, "mfa": mfa},
        )
        return self._issue(user.id, user.role, token, now)

    # ---------------------------------------------------------------- refresh
    async def refresh(self, token: str) -> PlatformTokens:
        now = self._clock()
        new_token, new_hash = new_refresh_token()
        role: PlatformRole | None = None
        reused = False
        async with self._sm() as s, s.begin():
            old = (
                await s.execute(
                    select(PlatformRefreshToken)
                    .where(PlatformRefreshToken.token_hash == hash_refresh_token(token))
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if old is None:
                raise PlatformAuthError
            user = await s.get(PlatformUser, old.platform_user_id)
            if old.replaced_by is not None:
                reused = True  # a used token came back: someone holds a copy
            elif (
                old.revoked_at is None
                and old.expires_at > now
                and user is not None
                and user.is_active
                and user.locked_at is None
            ):
                new = PlatformRefreshToken(
                    platform_user_id=old.platform_user_id,
                    token_hash=new_hash,
                    family_id=old.family_id,
                    expires_at=now + REFRESH_TOKEN_TTL,
                )
                s.add(new)
                await s.flush()
                old.used_at, old.replaced_by = now, new.id
                role = user.role
            if reused or role is None:
                await s.execute(
                    update(PlatformRefreshToken)
                    .where(
                        PlatformRefreshToken.family_id == old.family_id,
                        PlatformRefreshToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                )
            if reused:
                await platform_audit(
                    s,
                    actor_id=None,
                    action="platform.refresh_token_reused",
                    subject_type="platform_user",
                    subject_id=old.platform_user_id,
                    details={"result": "token family revoked"},
                )
            user_id = old.platform_user_id
        if reused:
            log.warning("platform refresh token reused: family revoked")
        if role is None:
            raise PlatformAuthError
        return self._issue(user_id, role, new_token, now)

    async def logout(self, token: str | None) -> None:
        if not token:
            return
        async with self._sm() as s, s.begin():
            row = (
                await s.execute(
                    select(PlatformRefreshToken).where(
                        PlatformRefreshToken.token_hash == hash_refresh_token(token)
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return
            await s.execute(
                update(PlatformRefreshToken)
                .where(
                    PlatformRefreshToken.family_id == row.family_id,
                    PlatformRefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=self._clock())
            )
            await platform_audit(
                s,
                actor_id=row.platform_user_id,
                action="platform.logout",
                subject_type="platform_user",
                subject_id=row.platform_user_id,
            )

    def _issue(
        self, user_id: uuid.UUID, role: PlatformRole, refresh_token: str, now: dt.datetime
    ) -> PlatformTokens:
        access = self._issuer.issue_platform_token(platform_user_id=user_id, role=role, now=now)
        return PlatformTokens(access, refresh_token, int(ACCESS_TOKEN_TTL.total_seconds()))
