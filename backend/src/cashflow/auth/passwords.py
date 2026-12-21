"""Password hashing with Argon2id (docs/BLUEPRINT.md section 12.3).

Argon2id is the OWASP first choice: it is slow *and* needs a lot of memory per guess, so an
attacker with a stolen hash can't test billions of passwords per second on GPUs.
The parameters are argon2-cffi's defaults: the RFC 9106 "low memory" profile
(time cost 3, 64 MiB, 4 lanes), stronger than the OWASP minimum (19 MiB, time cost 2).
Each hash stores its own parameters and salt, e.g. `$argon2id$v=19$m=65536,t=3,p=4$...`,
so raising them later only needs `needs_rehash` at the next successful login.
"""

from __future__ import annotations

import contextlib
import functools
import logging

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

log = logging.getLogger(__name__)

# NIST SP 800-63B-4: at least 15 characters when the password is the only factor; allow at
# least 64. Spaces and any Unicode are allowed; no "must contain a digit" rules.
MIN_LENGTH = 15
MAX_LENGTH = 128

_hasher = PasswordHasher()


class WeakPasswordError(ValueError):
    pass


def check_policy(password: str) -> None:
    if len(password) < MIN_LENGTH:
        raise WeakPasswordError(f"a password needs at least {MIN_LENGTH} characters")
    if len(password) > MAX_LENGTH:
        raise WeakPasswordError(f"a password can have at most {MAX_LENGTH} characters")


def hash_password(password: str) -> str:
    check_policy(password)
    return _hasher.hash(password)


@functools.cache
def _dummy_hash() -> str:
    return _hasher.hash("not-a-real-password-only-for-timing")


def verify_password(stored_hash: str | None, password: str) -> bool:
    """True only for the right password.

    With no user (or an SSO-only user, `stored_hash` None), a dummy hash is still checked,
    so "no such user" takes as long as "wrong password": the response time can't reveal
    which emails exist.
    """
    if stored_hash is None:
        with contextlib.suppress(VerifyMismatchError):
            _hasher.verify(_dummy_hash(), password)  # same cost as a real check
        return False
    try:
        return _hasher.verify(stored_hash, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError):
        log.error("stored password hash is not a valid Argon2 hash")
        return False


def hash_secret(value: str) -> str:
    """Argon2id for a generated secret that isn't a password (P3-22a: staff MFA recovery
    codes, 11 characters): the same hasher, without the password length rules."""
    return _hasher.hash(value)


def verify_secret(stored_hash: str, value: str) -> bool:
    try:
        return _hasher.verify(stored_hash, value)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)
