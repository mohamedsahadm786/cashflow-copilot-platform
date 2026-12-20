"""Staff MFA: TOTP enrolment, the code step, recovery codes and the admin reset (P3-22a,
ADR-045).

Every staff sign-in is password + code. After a correct password the API holds only a
5-minute MFA pending token (`auth/tokens.py`, audience `cashflow-platform-mfa`); this
service turns it into a session when the second factor is right:

    no MFA row / enrolled_at NULL  ->  start_enrolment: a new secret (shown once, sealed with
                                       KMS) + 10 recovery codes (shown once, Argon2id only)
                                   ->  confirm_enrolment(code): saved, and a session
    enrolled                       ->  verify(code) or recover(recovery code): a session

The rules (RFC 6238 section 5.2; OWASP Multifactor Authentication Cheat Sheet; NIST SP
800-63B section 5.2.2 rate limiting):
- the current 30-second step and one either side; **never a step at or before the last one
  accepted** (`last_step`), so a code seen over someone's shoulder can't be used again;
- **5 wrong codes in a row lock that person's MFA for 15 minutes** (audited); while locked,
  no code is even checked; a right code resets the count;
- a recovery code works once (`used_at`); using one is audited with how many are left;
- a platform admin can reset ANOTHER staff member's MFA (their row and codes deleted, their
  sessions ended, audited): they enrol again at the next sign-in. Nobody can switch it off.

Each check runs in one transaction with the MFA row locked (`FOR UPDATE`): two requests with
the same code can't both pass, and the session is written in the same commit.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.auth.login_limits import client_key
from cashflow.auth.passwords import hash_secret, verify_secret
from cashflow.auth.totp import (
    clean_recovery_code,
    from_base32,
    matching_step,
    new_recovery_codes,
    new_secret,
    otpauth_uri,
    to_base32,
)
from cashflow.db.models.platform import (
    PlatformMfaRecoveryCode,
    PlatformRefreshToken,
    PlatformUser,
    PlatformUserMfa,
)
from cashflow.platform.audit import platform_audit
from cashflow.platform.service import (
    PlatformAuthError,
    PlatformAuthService,
    PlatformTokens,
    utc_now,
)
from cashflow.security.envelope import Kms, Sealed, open_sealed, seal

MAX_FAILURES = 5
LOCK_TIME = dt.timedelta(minutes=15)


class MfaStateError(Exception):
    """The step doesn't fit the person's MFA state (e.g. enrolling twice)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class MfaLockedError(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("mfa locked")
        self.retry_after = retry_after


class WrongCodeError(Exception):
    """A wrong, malformed or already used code (one answer for all)."""


class StaffNotFoundError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Enrolment:
    secret: str  # base32, shown once
    otpauth_uri: str
    recovery_codes: list[str]  # shown once


@dataclass(frozen=True, slots=True)
class StaffMfaRow:
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    is_active: bool
    mfa: str  # "enrolled" | "not_enrolled" | "locked"
    enrolled_at: dt.datetime | None


# ---------------------------------------------------------------- pure rules
def lock_remaining(locked_until: dt.datetime | None, now: dt.datetime) -> int | None:
    """Seconds until the MFA lock ends (rounded up), or None when not locked."""
    if locked_until is None or locked_until <= now:
        return None
    return max(1, math.ceil((locked_until - now).total_seconds()))


def after_failure(failed_count: int, now: dt.datetime) -> tuple[int, dt.datetime | None]:
    """(new failed_count, locked_until). The 5th failure in a row locks for 15 minutes and
    starts the count again, so the next 15-minute window allows 5 more tries."""
    count = failed_count + 1
    if count >= MAX_FAILURES:
        return 0, now + LOCK_TIME
    return count, None


def mfa_context(platform_user_id: uuid.UUID) -> bytes:
    """The KMS context of a staff TOTP secret: no `tenant_id` key (no tenant context can equal
    it) and the person's id (a secret copied into another person's row fails to open)."""
    return json.dumps(
        {"kind": "platform_totp", "platform_user_id": str(platform_user_id), "scope": "platform"},
        sort_keys=True,
    ).encode()


# ---------------------------------------------------------------- the service
Check = Callable[[AsyncSession, PlatformUser, PlatformUserMfa, dt.datetime], Awaitable[str | None]]


class PlatformMfaService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        auth: PlatformAuthService,
        kms: Callable[[], Kms],
        clock: Callable[[], dt.datetime] = utc_now,
    ) -> None:
        self._sm, self._auth, self._kms = sessionmaker, auth, kms
        self.clock = clock  # tests move it (the 30-second steps, the 15-minute lock)

    async def _active_user(self, s: AsyncSession, user_id: uuid.UUID) -> PlatformUser:
        user = await s.get(PlatformUser, user_id)
        if user is None or not user.is_active or user.locked_at is not None:
            raise PlatformAuthError
        return user

    async def _row(self, s: AsyncSession, user_id: uuid.UUID) -> PlatformUserMfa | None:
        return (
            await s.execute(
                select(PlatformUserMfa)
                .where(PlatformUserMfa.platform_user_id == user_id)
                .with_for_update()
            )
        ).scalar_one_or_none()

    # ------------------------------------------------------------- enrolment
    async def start_enrolment(self, user_id: uuid.UUID) -> Enrolment:
        """A new secret and 10 recovery codes, replacing any unconfirmed ones. Refused once
        enrolled (409) and while locked (a restart doesn't reset the failure count)."""
        now = self.clock()
        secret_b32 = to_base32(new_secret())
        codes = new_recovery_codes()
        hashes = await asyncio.to_thread(lambda: [hash_secret(c) for c in codes])
        kms = self._kms()
        sealed = await asyncio.to_thread(seal, kms, secret_b32, mfa_context(user_id))
        async with self._sm() as s, s.begin():
            user = await self._active_user(s, user_id)
            values = {
                "secret_ciphertext": sealed.ciphertext,
                "wrapped_data_key": sealed.wrapped_data_key,
                "kms_key_id": sealed.kms_key_id,
            }
            # Two parallel starts: one inserts, the other waits on the row lock below.
            await s.execute(
                insert(PlatformUserMfa)
                .values(platform_user_id=user_id, **values)
                .on_conflict_do_nothing(index_elements=["platform_user_id"])
            )
            row = await self._row(s, user_id)
            if row is None:  # deleted by a reset between the two statements
                raise MfaStateError("mfa-state", "Sign in again")
            if row.enrolled_at is not None:
                raise MfaStateError("mfa-enrolled", "This account already has an app set up")
            if (wait := lock_remaining(row.locked_until, now)) is not None:
                raise MfaLockedError(wait)
            row.secret_ciphertext = sealed.ciphertext
            row.wrapped_data_key = sealed.wrapped_data_key
            row.kms_key_id = sealed.kms_key_id
            await s.execute(
                delete(PlatformMfaRecoveryCode).where(
                    PlatformMfaRecoveryCode.platform_user_id == user_id
                )
            )
            s.add_all(
                PlatformMfaRecoveryCode(platform_user_id=user_id, code_hash=h) for h in hashes
            )
            await platform_audit(
                s,
                actor_id=user_id,
                action="platform.mfa_enrol_started",
                subject_type="platform_user",
                subject_id=user_id,
            )
        return Enrolment(secret_b32, otpauth_uri(user.email, secret_b32), codes)

    async def confirm_enrolment(
        self, user_id: uuid.UUID, code: str, ip: str | None
    ) -> PlatformTokens:
        async def check(
            s: AsyncSession, user: PlatformUser, row: PlatformUserMfa, now: dt.datetime
        ) -> str | None:
            if not await self._totp_ok(row, code, now):
                return None
            row.enrolled_at = now
            await platform_audit(
                s,
                actor_id=user.id,
                action="platform.mfa_enrolled",
                subject_type="platform_user",
                subject_id=user.id,
                details={"ip": client_key(ip)},
            )
            return "totp_enrolled"

        return await self._attempt(user_id, ip, "enrol", enrolled=False, check=check)

    # ------------------------------------------------------------- sign-in
    async def verify(self, user_id: uuid.UUID, code: str, ip: str | None) -> PlatformTokens:
        async def check(
            s: AsyncSession, user: PlatformUser, row: PlatformUserMfa, now: dt.datetime
        ) -> str | None:
            return "totp" if await self._totp_ok(row, code, now) else None

        return await self._attempt(user_id, ip, "verify", enrolled=True, check=check)

    async def recover(self, user_id: uuid.UUID, code: str, ip: str | None) -> PlatformTokens:
        wanted = clean_recovery_code(code)

        async def check(
            s: AsyncSession, user: PlatformUser, row: PlatformUserMfa, now: dt.datetime
        ) -> str | None:
            if wanted is None:
                return None
            unused = (
                (
                    await s.execute(
                        select(PlatformMfaRecoveryCode).where(
                            PlatformMfaRecoveryCode.platform_user_id == user.id,
                            PlatformMfaRecoveryCode.used_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            hit = await asyncio.to_thread(
                lambda: next((c for c in unused if verify_secret(c.code_hash, wanted)), None)
            )
            if hit is None:
                return None
            hit.used_at = now
            await platform_audit(
                s,
                actor_id=user.id,
                action="platform.mfa_recovery_code_used",
                subject_type="platform_user",
                subject_id=user.id,
                details={"ip": client_key(ip), "codes_left": len(unused) - 1},
            )
            return "recovery_code"

        return await self._attempt(user_id, ip, "recovery", enrolled=True, check=check)

    async def _totp_ok(self, row: PlatformUserMfa, code: str, now: dt.datetime) -> bool:
        sealed = Sealed(row.secret_ciphertext, row.wrapped_data_key, row.kms_key_id)
        secret_b32 = await asyncio.to_thread(
            open_sealed, self._kms(), sealed, mfa_context(row.platform_user_id)
        )
        step = matching_step(from_base32(secret_b32), code, now.timestamp(), row.last_step)
        if step is None:
            return False
        row.last_step = step
        return True

    async def _attempt(
        self, user_id: uuid.UUID, ip: str | None, stage: str, *, enrolled: bool, check: Check
    ) -> PlatformTokens:
        now, ip_key = self.clock(), client_key(ip)
        locked_for: int | None = None
        tokens: PlatformTokens | None = None
        async with self._sm() as s, s.begin():
            user = await self._active_user(s, user_id)
            row = await self._row(s, user_id)
            if row is None or (row.enrolled_at is not None) != enrolled:
                # Enrolment confirmed elsewhere, or reset by an admin meanwhile.
                raise MfaStateError("mfa-state", "Sign in again")
            if (wait := lock_remaining(row.locked_until, now)) is not None:
                raise MfaLockedError(wait)  # nothing checked, nothing counted
            method = await check(s, user, row, now)
            if method is None:
                row.failed_count, row.locked_until = after_failure(row.failed_count, now)
                await platform_audit(
                    s,
                    actor_id=None,
                    action="platform.mfa_failed",
                    subject_type="platform_user",
                    subject_id=user_id,
                    details={"stage": stage, "ip": ip_key},
                )
                if row.locked_until is not None:
                    locked_for = int(LOCK_TIME.total_seconds())
                    await platform_audit(
                        s,
                        actor_id=None,
                        action="platform.mfa_locked",
                        subject_type="platform_user",
                        subject_id=user_id,
                        details={"minutes": int(LOCK_TIME.total_seconds() // 60), "ip": ip_key},
                    )
            else:
                row.failed_count, row.locked_until = 0, None
                tokens = await self._auth.session_in(s, user, now, ip_key, method)
        if locked_for is not None:
            raise MfaLockedError(locked_for)
        if tokens is None:
            raise WrongCodeError
        return tokens

    # ------------------------------------------------------------- the admin side
    async def staff(self) -> list[StaffMfaRow]:
        now = self.clock()
        async with self._sm() as s, s.begin():
            rows = (
                await s.execute(
                    select(PlatformUser, PlatformUserMfa)
                    .outerjoin(PlatformUserMfa, PlatformUserMfa.platform_user_id == PlatformUser.id)
                    .order_by(PlatformUser.email)
                )
            ).all()
        out: list[StaffMfaRow] = []
        for user, mfa in rows:
            state = "not_enrolled"
            if mfa is not None and lock_remaining(mfa.locked_until, now) is not None:
                state = "locked"
            elif mfa is not None and mfa.enrolled_at is not None:
                state = "enrolled"
            out.append(
                StaffMfaRow(
                    user_id=user.id,
                    email=user.email,
                    display_name=user.display_name,
                    role=user.role.value,
                    is_active=user.is_active,
                    mfa=state,
                    enrolled_at=mfa.enrolled_at if mfa is not None else None,
                )
            )
        return out

    async def reset(self, admin_id: uuid.UUID, target_id: uuid.UUID) -> bool:
        """Delete another staff member's MFA (and recovery codes) and end their sessions.
        Returns whether they had enrolled. Never one's own: that would let a stolen session
        swap the second factor."""
        if admin_id == target_id:
            raise MfaStateError("own-mfa", "You can't reset your own MFA")
        now = self.clock()
        async with self._sm() as s, s.begin():
            if await s.get(PlatformUser, target_id) is None:
                raise StaffNotFoundError
            was = await s.scalar(
                select(PlatformUserMfa.enrolled_at).where(
                    PlatformUserMfa.platform_user_id == target_id
                )
            )
            await s.execute(
                delete(PlatformUserMfa).where(PlatformUserMfa.platform_user_id == target_id)
            )
            await s.execute(
                update(PlatformRefreshToken)
                .where(
                    PlatformRefreshToken.platform_user_id == target_id,
                    PlatformRefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            await platform_audit(
                s,
                actor_id=admin_id,
                action="platform.mfa_reset",
                subject_type="platform_user",
                subject_id=target_id,
                details={"was_enrolled": was is not None},
            )
        return was is not None
