"""Login, refresh and logout (docs/BLUEPRINT.md sections 12.1 and 12.3).

Login: limits -> pre-tenant lookup -> Argon2id check -> tenant transaction (new token family).
SSO login (2.7): the identity provider proved who it is (`auth/oidc.py`, `auth/sso.py`); from
there it is the same: one tenant transaction, a new token family, our own tokens.
Every failure looks the same to the caller ("invalid tenant, email or password"), whether
the tenant, the user or the password was wrong, so nobody can probe which accounts exist.

Refresh (rotation + reuse detection): each refresh token works once. Using it creates the
next token in the same *family* and marks the old one `replaced_by`. If a token that was
already used comes back, someone holds a copy (the real user or a thief, we can't tell
which), so the whole family is revoked and both are logged out.

Known trade-off: two browser tabs refreshing with the same token at the same moment look
like reuse, and the user is logged out. The web app must let one tab refresh at a time
(a Web Lock), rather than this service accepting reuse within a grace period.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.auth.login_limits import (
    ACCOUNT_FAILURES,
    LoginLimiter,
    account_key,
    client_key,
)
from cashflow.auth.lookups import (
    RefreshTokenRef,
    find_local_user,
    find_refresh_token,
    find_sso_identity,
)
from cashflow.auth.passwords import hash_password, needs_rehash, verify_password
from cashflow.auth.sso import Identity, SsoConfig, SsoRefusedError, domain_allowed
from cashflow.auth.tokens import (
    ACCESS_TOKEN_TTL,
    REFRESH_TOKEN_TTL,
    TokenIssuer,
    hash_refresh_token,
    new_refresh_token,
)
from cashflow.db.enums import ActorType, Role
from cashflow.db.models.access import RefreshToken, SsoIdentity, User
from cashflow.oauth.service import revoke_user_grants
from cashflow.onboarding.invites import (
    InviteInvalidError,
    find_invite,
    mark_accepted,
    redeem_invite,
)
from cashflow.ratelimit import RateLimiter, Rule
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)


class InvalidCredentialsError(Exception):
    pass


class AccountLockedError(Exception):
    pass


class InvalidRefreshError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    refresh_token: str
    expires_in: int  # seconds, for the client's refresh timer


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def revoke_user_sessions(
    s: AsyncSession, user_id: uuid.UUID, reason: str, now: dt.datetime
) -> None:
    """6.6c: a deactivation or a role change ends the person's sessions at once, inside the
    caller's tenant transaction: every live refresh token (so no new access token; the current
    one lives at most 15 minutes) and every MCP grant (`user_disabled` / `role_changed`)."""
    await s.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await revoke_user_grants(s, user_id, reason, now)


class AuthService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        issuer: TokenIssuer,
        limiter: LoginLimiter,
        clock: Callable[[], dt.datetime] = utc_now,
        *,
        rate_limiter: RateLimiter | None = None,
        refresh_rule: Rule | None = None,
        reuse_grace: dt.timedelta = dt.timedelta(0),
    ) -> None:
        self._sm = sessionmaker
        self._issuer = issuer
        self._limiter = limiter
        self._clock = clock
        self._rate_limiter = rate_limiter
        self._refresh_rule = refresh_rule
        self._reuse_grace = reuse_grace

    # ------------------------------------------------------------------ login
    async def login(
        self, tenant_slug: str, email: str, password: str, ip: str | None
    ) -> IssuedTokens:
        ip_key, account = client_key(ip), account_key(tenant_slug, email)
        await self._limiter.check(ip_key, account)  # raises LoginLimitedError / Unavailable

        user = await find_local_user(self._sm, tenant_slug, email)
        if user is None or not verify_password(user.password_hash, password):
            counts = await self._limiter.record_failure(ip_key, account)
            if user is not None and counts.account >= ACCOUNT_FAILURES and user.locked_at is None:
                await self._lock(user.tenant_id, user.user_id)
            raise InvalidCredentialsError
        # Only reached with the right password, so these answers reveal nothing to a guesser.
        if not user.is_active:
            raise InvalidCredentialsError
        if user.locked_at is not None:
            raise AccountLockedError
        await self._limiter.record_success(ip_key, account)

        now = self._clock()
        token, token_hash = new_refresh_token()
        async with tenant_transaction(self._sm, user.tenant_id) as s:
            if user.password_hash is not None and needs_rehash(user.password_hash):
                await s.execute(  # stronger parameters
                    update(User)
                    .where(User.id == user.user_id)
                    .values(password_hash=hash_password(password))
                )
            await self._open_session(
                s, user.tenant_id, user.user_id, token_hash, now, {"method": "password"}
            )
        return self._issue(user.user_id, user.tenant_id, user.role, token, now)

    async def _open_session(
        self,
        s: AsyncSession,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        token_hash: str,
        now: dt.datetime,
        details: dict[str, str],
    ) -> None:
        """What every login does once the user is known: a new token family, audited."""
        await s.execute(update(User).where(User.id == user_id).values(last_login_at=now))
        s.add(
            RefreshToken(
                tenant_id=tenant_id,
                user_id=user_id,
                token_hash=token_hash,
                family_id=uuid.uuid4(),  # a new login starts a new family
                expires_at=now + REFRESH_TOKEN_TTL,
            )
        )
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.USER,
            actor_id=user_id,
            action="user.login",
            subject_type="user",
            subject_id=user_id,
            details=details,
        )
        log.info("login", extra={"tenant_id": str(tenant_id), "user_id": str(user_id)} | details)

    # ------------------------------------------------------------- SSO login (2.7)
    async def sso_login(self, config: SsoConfig, identity: Identity) -> IssuedTokens:
        """The provider proved who this is. A known identity logs in. The first time, only a
        user a tenant admin invited, with an allowed email domain, and no other account of this
        provider linked. Raises SsoRefusedError (the caller audits it: `audit_sso_refused`)."""
        details = {"method": "sso", "provider": config.provider.value}
        known = await find_sso_identity(self._sm, identity.issuer, identity.subject)
        now = self._clock()
        token, token_hash = new_refresh_token()
        if known is not None:
            if known.tenant_id != config.tenant_id:
                raise SsoRefusedError("identity_of_another_tenant")
            if not known.is_active:
                raise SsoRefusedError("user_inactive")
            if known.locked_at is not None:
                raise SsoRefusedError("user_locked")
            async with tenant_transaction(self._sm, config.tenant_id) as s:
                await s.execute(
                    update(SsoIdentity)
                    .where(SsoIdentity.id == known.identity_id)
                    .values(last_login_at=now)
                )
                await self._open_session(
                    s, config.tenant_id, known.user_id, token_hash, now, details
                )
            return self._issue(known.user_id, config.tenant_id, known.role, token, now)

        if not domain_allowed(config, identity.email):
            raise SsoRefusedError("email_domain_not_allowed")
        try:
            async with tenant_transaction(self._sm, config.tenant_id) as s:
                user = (
                    await s.execute(select(User).where(User.email == identity.email))
                ).scalar_one_or_none()
                if user is None:
                    raise SsoRefusedError("not_invited")  # no self-sign-up into a tenant
                if not user.is_active:
                    raise SsoRefusedError("user_inactive")
                if user.locked_at is not None:
                    raise SsoRefusedError("user_locked")
                linked = (
                    await s.execute(
                        select(SsoIdentity.id).where(
                            SsoIdentity.user_id == user.id,
                            SsoIdentity.provider == config.provider,
                        )
                    )
                ).first()
                if linked is not None:
                    # The invited user already signs in with another account of this provider.
                    raise SsoRefusedError("user_linked_to_another_account")
                s.add(
                    SsoIdentity(
                        tenant_id=config.tenant_id,
                        user_id=user.id,
                        provider=config.provider,
                        issuer=identity.issuer,
                        subject=identity.subject,
                        last_login_at=now,
                    )
                )
                await audit.append(
                    s,
                    tenant_id=config.tenant_id,
                    actor_type=ActorType.USER,
                    actor_id=user.id,
                    action="user.sso_linked",
                    subject_type="user",
                    subject_id=user.id,
                    details={"provider": config.provider.value, "issuer": identity.issuer},
                )
                # 6.6c: an invited person's first SSO login uses up the invitation.
                await mark_accepted(s, user.id, now)
                await self._open_session(s, config.tenant_id, user.id, token_hash, now, details)
                role, user_id = user.role, user.id
        except IntegrityError:
            # The same identity linked by a parallel first login a moment earlier.
            raise SsoRefusedError("linked_concurrently") from None
        return self._issue(user_id, config.tenant_id, role, token, now)

    # --------------------------------------------------------- invitation (6.6c)
    async def accept_invite(self, token: str, password: str) -> IssuedTokens:
        """The invited person sets their password (the 12.3 rules) and is signed in, in one
        tenant transaction: the invitation is used up, the user gets a password, a new token
        family starts. Raises InviteInvalidError (unknown / expired / used / revoked) or
        WeakPasswordError (before anything is looked up)."""
        password_hash = hash_password(password)
        ref = await find_invite(self._sm, token)
        if ref is None:
            raise InviteInvalidError("unknown")
        now = self._clock()
        refresh_token, refresh_hash = new_refresh_token()
        async with tenant_transaction(self._sm, ref.tenant_id) as s:
            user = await redeem_invite(s, ref, password_hash, now)
            await self._open_session(
                s, ref.tenant_id, user.id, refresh_hash, now, {"method": "invite"}
            )
            user_id, role = user.id, user.role
        return self._issue(user_id, ref.tenant_id, role, refresh_token, now)

    async def audit_sso_refused(self, config: SsoConfig, reason: str) -> None:
        """A refused SSO login is a security event: audited in the tenant it tried to enter."""
        async with tenant_transaction(self._sm, config.tenant_id) as s:
            await audit.append(
                s,
                tenant_id=config.tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="user.sso_refused",
                subject_type="tenant",
                subject_id=config.tenant_id,
                details={"provider": config.provider.value, "reason": reason},
            )
        log.warning(
            "sso login refused",
            extra={
                "tenant_id": str(config.tenant_id),
                "provider": config.provider.value,
                "reason": reason,
            },
        )

    async def _lock(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Login limit L3. The lock lives on the user row, so a Redis restart can't undo it;
        a password reset or a tenant_admin clears it."""
        async with tenant_transaction(self._sm, tenant_id) as s:
            await s.execute(
                update(User)
                .where(User.id == user_id, User.locked_at.is_(None))
                .values(locked_at=self._clock())
            )
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="user.login_locked",
                subject_type="user",
                subject_id=user_id,
                details={"reason": "too many failed logins (limit L3)"},
            )
        log.warning(
            "account locked after repeated failed logins",
            extra={"tenant_id": str(tenant_id), "user_id": str(user_id)},
        )

    # ---------------------------------------------------------------- refresh
    async def refresh(self, token: str) -> IssuedTokens:
        ref = await find_refresh_token(self._sm, hash_refresh_token(token))
        if ref is None:
            raise InvalidRefreshError
        if ref.state == "used" and self._reuse_grace <= dt.timedelta(0):
            await self._revoke_family(ref, reason="reuse")
            raise InvalidRefreshError
        if ref.state not in ("active", "used"):
            raise InvalidRefreshError
        if self._rate_limiter is not None and self._refresh_rule is not None:
            # L4: 10 refreshes a minute per user (raises RateLimitedError -> 429). Only now
            # is the user known; the token is still unused, so a retry later works.
            await self._rate_limiter.enforce(
                f"t:{ref.tenant_id}:rl:refresh:{ref.user_id}", self._refresh_rule
            )

        now = self._clock()
        outcome: str
        new_token, new_hash = new_refresh_token()
        role: Role | None = None
        async with tenant_transaction(self._sm, ref.tenant_id) as s:
            # FOR UPDATE: two requests with the same token are serialised here, so only one
            # can win; the other then sees replaced_by and is treated as reuse.
            old = (
                await s.execute(
                    select(RefreshToken).where(RefreshToken.id == ref.token_id).with_for_update()
                )
            ).scalar_one()
            user = await s.get(User, ref.user_id)
            # The token this request rotates: normally the presented one; inside the reuse
            # grace, its successor (6.2a): a reload or a second tab can lose the response
            # that carried the successor, so the browser still holds the old cookie.
            successor: RefreshToken | None = None
            if old.replaced_by is not None:
                successor = await self._grace_successor(s, old, now)
            grace = successor is not None
            head: RefreshToken = successor if successor is not None else old
            if old.replaced_by is not None and not grace:
                outcome = "reuse"
            elif old.revoked_at is not None or old.expires_at <= now:
                outcome = "invalid"
            elif user is None or not user.is_active or user.locked_at is not None:
                outcome = "user_disabled"
            else:
                new = RefreshToken(
                    tenant_id=ref.tenant_id,
                    user_id=ref.user_id,
                    token_hash=new_hash,
                    family_id=old.family_id,
                    expires_at=now + REFRESH_TOKEN_TTL,
                )
                s.add(new)
                await s.flush()  # gets new.id from the database (uuidv7)
                # One live token per family: the successor that never reached the browser
                # is retired too (if it shows up later, the same grace or reuse rule applies).
                head.used_at, head.replaced_by = now, new.id
                role = user.role  # the role as it is now, not as it was at login
                outcome = "grace" if grace else "rotated"
            if outcome in ("reuse", "user_disabled"):
                await self._revoke_in(s, ref.family_id, now)
            if outcome == "reuse":
                await self._audit_reuse(s, ref)
            if outcome == "grace":
                await self._audit_grace(s, ref)

        if outcome == "reuse":
            self._log_reuse(ref)
        if outcome == "grace":
            log.info(
                "rotated refresh token reused inside the grace period: rotated again",
                extra={"tenant_id": str(ref.tenant_id), "user_id": str(ref.user_id)},
            )
        if role is None:
            raise InvalidRefreshError
        return self._issue(ref.user_id, ref.tenant_id, role, new_token, now)

    # ----------------------------------------------------------------- logout
    async def logout(self, token: str | None) -> None:
        """Revoke the whole family, and the user's MCP grants (4.4). Unknown or missing tokens
        are fine: logout is idempotent."""
        if not token:
            return
        ref = await find_refresh_token(self._sm, hash_refresh_token(token))
        if ref is not None:
            await self._revoke_family(ref, reason="logout")

    # ---------------------------------------------------------------- helpers
    async def _revoke_family(self, ref: RefreshTokenRef, *, reason: str) -> None:
        async with tenant_transaction(self._sm, ref.tenant_id) as s:
            await self._revoke_in(s, ref.family_id, self._clock())
            if reason == "reuse":
                await self._audit_reuse(s, ref)
            if reason == "logout":
                # 4.4 (ADR-030): signing out also ends what this person allowed MCP clients
                # (Claude Code loses access at its next request, not in 15 minutes).
                await revoke_user_grants(s, ref.user_id, "logout", self._clock())
        if reason == "reuse":
            self._log_reuse(ref)

    @staticmethod
    async def _revoke_in(s: AsyncSession, family_id: uuid.UUID, now: dt.datetime) -> None:
        await s.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )

    async def _grace_successor(
        self, s: AsyncSession, old: RefreshToken, now: dt.datetime
    ) -> RefreshToken | None:
        """The presented token's successor, locked, when the reuse may be forgiven: the
        presented token was rotated at most `reuse_grace` ago, the family is not revoked, and
        the successor itself was never used (it never reached the browser). Else None."""
        if (
            self._reuse_grace <= dt.timedelta(0)
            or old.used_at is None
            or old.revoked_at is not None
            or now - old.used_at > self._reuse_grace
        ):
            return None
        successor = (
            await s.execute(
                select(RefreshToken).where(RefreshToken.id == old.replaced_by).with_for_update()
            )
        ).scalar_one_or_none()
        if (
            successor is None
            or successor.used_at is not None
            or successor.revoked_at is not None
            or successor.expires_at <= now
        ):
            return None
        return successor

    @staticmethod
    async def _audit_grace(s: AsyncSession, ref: RefreshTokenRef) -> None:
        await audit.append(
            s,
            tenant_id=ref.tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="user.refresh_token_grace",
            subject_type="user",
            subject_id=ref.user_id,
            details={
                "family_id": str(ref.family_id),
                "result": "rotated again inside the grace period",
            },
        )

    @staticmethod
    async def _audit_reuse(s: AsyncSession, ref: RefreshTokenRef) -> None:
        await audit.append(
            s,
            tenant_id=ref.tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="user.refresh_token_reused",
            subject_type="user",
            subject_id=ref.user_id,
            details={"family_id": str(ref.family_id), "result": "token family revoked"},
        )

    @staticmethod
    def _log_reuse(ref: RefreshTokenRef) -> None:
        log.warning(
            "refresh token reused: token family revoked",
            extra={"tenant_id": str(ref.tenant_id), "user_id": str(ref.user_id)},
        )

    def _issue(
        self,
        user_id: uuid.UUID,
        tenant_id: uuid.UUID,
        role: Role,
        refresh_token: str,
        now: dt.datetime,
    ) -> IssuedTokens:
        access = self._issuer.issue_access_token(
            user_id=user_id, tenant_id=tenant_id, role=role, now=now
        )
        return IssuedTokens(
            access_token=access,
            refresh_token=refresh_token,
            expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
        )
