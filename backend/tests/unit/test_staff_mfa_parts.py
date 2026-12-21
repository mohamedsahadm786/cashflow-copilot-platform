"""Staff MFA's pure parts (P3-22a, ADR-045): TOTP against the RFC 6238 test vectors, the
+-1 step window, the replay rule, the 5-failures / 15-minute lock with an injected clock,
recovery codes (format, normalising, Argon2id single hash), the base32 secret and otpauth
link, the sealing context, and the MFA pending token that no other verifier accepts.
The database halves run in tests/integration/test_staff_mfa.py."""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from urllib.parse import parse_qs, urlparse

import pytest

from cashflow.auth import totp
from cashflow.auth.keys import load_signing_key
from cashflow.auth.passwords import hash_secret, verify_secret
from cashflow.auth.tokens import MFA_TOKEN_TTL, InvalidTokenError, TokenIssuer
from cashflow.db.enums import PlatformRole
from cashflow.db.models.platform import PlatformRefreshToken, PlatformUser
from cashflow.platform.mfa import (
    LOCK_TIME,
    MAX_FAILURES,
    after_failure,
    lock_remaining,
    mfa_context,
)
from cashflow.platform.service import PlatformAuthService
from cashflow.security.envelope import DecryptionError, LocalKms, open_sealed, seal
from tests.conftest import make_settings

# RFC 6238 Appendix B: the SHA1 seed is the ASCII string "12345678901234567890".
RFC_SEED = b"12345678901234567890"
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]
NOW = dt.datetime(2026, 12, 21, 9, 0, 15, tzinfo=dt.UTC)


@pytest.mark.parametrize(("unix_time", "expected"), RFC_VECTORS)
def test_rfc6238_sha1_vectors(unix_time: int, expected: str) -> None:
    assert totp.totp(RFC_SEED, unix_time, digits=8) == expected


def test_rfc4226_hotp_vectors() -> None:
    # RFC 4226 Appendix D, counters 0-9 (6 digits): the truncation the TOTP builds on.
    expected = [
        "755224",
        "287082",
        "359152",
        "969429",
        "338314",
        "254676",
        "287922",
        "162583",
        "399871",
        "520489",
    ]
    assert [totp.hotp(RFC_SEED, c) for c in range(10)] == expected


def test_six_digits_and_a_thirty_second_step() -> None:
    assert totp.totp(RFC_SEED, 59) == "287082"  # the last 6 of the 8-digit vector
    assert totp.step_at(59) == 1 and totp.step_at(60) == 2 and totp.step_at(29.9) == 0


def test_the_current_step_and_one_either_side_are_accepted() -> None:
    secret = totp.new_secret()
    t = 1_800_000_015.0
    now = totp.step_at(t)
    for offset in (-1, 0, 1):
        code = totp.hotp(secret, now + offset)
        assert totp.matching_step(secret, code, t, None) == now + offset
    for offset in (-2, 2):
        assert totp.matching_step(secret, totp.hotp(secret, now + offset), t, None) is None


def test_a_step_is_never_accepted_twice() -> None:
    secret = totp.new_secret()
    t = 1_800_000_015.0
    now = totp.step_at(t)
    code = totp.hotp(secret, now)
    assert totp.matching_step(secret, code, t, None) == now
    assert totp.matching_step(secret, code, t, now) is None  # the same code again
    assert totp.matching_step(secret, totp.hotp(secret, now - 1), t, now) is None  # older
    assert totp.matching_step(secret, totp.hotp(secret, now + 1), t, now) == now + 1


def test_spaces_are_ignored_and_anything_else_is_refused() -> None:
    secret = totp.new_secret()
    t = 1_800_000_015.0
    code = totp.totp(secret, t)
    assert totp.matching_step(secret, f"{code[:3]} {code[3:]}", t, None) is not None
    for bad in ("", "12345", "1234567", "abcdef", code + "0"):
        assert totp.matching_step(secret, bad, t, None) is None


def test_the_secret_is_160_bits_and_round_trips_as_base32() -> None:
    secret = totp.new_secret()
    assert len(secret) == 20
    text = totp.to_base32(secret)
    assert len(text) == 32 and "=" not in text
    assert set(text) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    assert totp.from_base32(text) == secret
    assert totp.from_base32(text.lower()) == secret
    assert totp.new_secret() != secret


def test_the_otpauth_link_is_what_authenticator_apps_read() -> None:
    secret = totp.to_base32(totp.new_secret())
    uri = totp.otpauth_uri("ops@cashflow.example", secret)
    assert uri.startswith("otpauth://totp/Cashflow%20Copilot:ops@cashflow.example?")
    query = parse_qs(urlparse(uri).query)
    assert query == {
        "secret": [secret],
        "issuer": ["Cashflow Copilot"],
        "algorithm": ["SHA1"],
        "digits": ["6"],
        "period": ["30"],
    }


# ---------------------------------------------------------------- the lock (injected clock)
def test_five_failures_lock_for_fifteen_minutes() -> None:
    count, until = 0, None
    for _ in range(MAX_FAILURES - 1):
        count, until = after_failure(count, NOW)
        assert until is None
    assert count == 4
    count, until = after_failure(count, NOW)
    assert (count, until) == (0, NOW + dt.timedelta(minutes=15))
    assert dt.timedelta(minutes=15) == LOCK_TIME
    assert lock_remaining(until, NOW) == 900
    assert lock_remaining(until, NOW + dt.timedelta(minutes=14, seconds=59, milliseconds=1)) == 1
    assert lock_remaining(until, NOW + dt.timedelta(minutes=15)) is None  # unlocked
    assert lock_remaining(None, NOW) is None


# ---------------------------------------------------------------- recovery codes
def test_ten_recovery_codes_unambiguous_and_grouped() -> None:
    codes = totp.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    for code in codes:
        assert len(code) == 11 and code[5] == "-"
        assert set(code.replace("-", "")) <= set(totp.RECOVERY_ALPHABET)
    assert not set("01IO") & set(totp.RECOVERY_ALPHABET)
    assert len(totp.RECOVERY_ALPHABET) == 32  # 10 characters = 50 bits


def test_a_recovery_code_is_read_however_it_is_typed() -> None:
    code = totp.new_recovery_codes()[0]
    assert totp.clean_recovery_code(code) == code
    assert totp.clean_recovery_code(code.lower().replace("-", " ")) == code
    assert totp.clean_recovery_code(code.replace("-", "")) == code
    for bad in ("", "ABCDE-ABCD", "ABCDE-ABCDEF", "ABCDE-ABCD0", "ABCDE-ABCDI"):
        assert totp.clean_recovery_code(bad) is None


def test_recovery_codes_are_stored_as_argon2id_hashes() -> None:
    code = totp.new_recovery_codes()[0]
    stored = hash_secret(code)
    assert stored.startswith("$argon2id$") and code not in stored
    assert verify_secret(stored, code)
    assert not verify_secret(stored, totp.new_recovery_codes()[0])
    assert not verify_secret("not-a-hash", code)


# ---------------------------------------------------------------- the sealed secret
def test_the_secret_is_sealed_under_the_persons_platform_context() -> None:
    kms = LocalKms(bytes(32))
    alice, bob = uuid.uuid4(), uuid.uuid4()
    secret = totp.to_base32(totp.new_secret())
    sealed = seal(kms, secret, mfa_context(alice))
    assert secret.encode() not in sealed.ciphertext
    assert open_sealed(kms, sealed, mfa_context(alice)) == secret
    with pytest.raises(DecryptionError):
        open_sealed(kms, sealed, mfa_context(bob))  # copied into another person's row
    assert b"tenant_id" not in mfa_context(alice)


# ---------------------------------------------------------------- the pending token
def _issuer() -> TokenIssuer:
    s = make_settings()
    return TokenIssuer(load_signing_key(s.jwt_private_key_path, s.jwt_public_key_path), "iss")


def test_the_pending_token_grants_nothing_but_the_mfa_step() -> None:
    issuer = _issuer()
    staff = uuid.uuid4()
    now = dt.datetime.now(dt.UTC)
    pending = issuer.issue_mfa_token(platform_user_id=staff, now=now)
    assert issuer.verify_mfa_token(pending) == staff
    with pytest.raises(InvalidTokenError):
        issuer.verify_platform_token(pending)  # every platform endpoint
    with pytest.raises(InvalidTokenError):
        issuer.verify_access_token(pending)  # every tenant endpoint
    session = issuer.issue_platform_token(
        platform_user_id=staff, role=PlatformRole.PLATFORM_ADMIN, now=now
    )
    with pytest.raises(InvalidTokenError):
        issuer.verify_mfa_token(session)  # a session token is not a pending one either
    assert dt.timedelta(minutes=5) == MFA_TOKEN_TTL
    old = issuer.issue_mfa_token(platform_user_id=staff, now=now - dt.timedelta(minutes=6))
    with pytest.raises(InvalidTokenError):
        issuer.verify_mfa_token(old)  # past 5 minutes (+30 s leeway)


def test_the_pending_token_carries_no_role() -> None:
    issuer = _issuer()
    pending = issuer.issue_mfa_token(platform_user_id=uuid.uuid4(), now=dt.datetime.now(dt.UTC))
    payload = pending.split(".")[1]
    claims = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode()
    assert '"prole"' not in claims and '"role"' not in claims and '"tid"' not in claims


class _FakeSession:
    """Just enough of AsyncSession for `session_in` (execute / add / flush)."""

    def __init__(self) -> None:
        self.added: list[object] = []

    async def execute(self, statement: object) -> None:
        return None

    def add(self, row: object) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        return None


async def test_the_session_is_signed_with_the_auth_clock_not_the_mfa_clock() -> None:
    """CI 21 Dec (PR #150): the integration tests move the MFA clock 30 s per sign-in, and the
    session was signed with that time, so from the second sign-in its `iat` was more than the
    30 s leeway in the future and every verifier refused it (401). `session_in` now takes no
    time from its caller: it uses the auth service's own clock."""
    issuer = _issuer()
    auth = PlatformAuthService(None, issuer, None, None)  # type: ignore[arg-type]
    user = PlatformUser(id=uuid.uuid4(), role=PlatformRole.PLATFORM_ADMIN)
    session = _FakeSession()
    tokens = await auth.session_in(session, user, "203.0.113.0", "totp")  # type: ignore[arg-type]
    assert issuer.verify_platform_token(tokens.access_token).platform_user_id == user.id
    assert any(isinstance(r, PlatformRefreshToken) for r in session.added)
