"""Access tokens (signed JWTs) and refresh tokens (random strings) (docs/BLUEPRINT.md 12.1).

Access token: an ES256 JWT that lives 15 minutes. It is checked by signature and expiry
alone, with **no database lookup**, which is why it must be short-lived: a deactivated user
keeps access for at most 15 minutes.

Refresh token: 32 random bytes, sent only in an HttpOnly cookie. The database stores only
its SHA-256, so a stolen database backup can't be replayed as tokens. Each use replaces it
(rotation); see `cashflow.auth.service`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from typing import Any

import jwt

from cashflow.auth.keys import SigningKey, public_jwk
from cashflow.db.enums import PlatformRole, Role

ALGORITHM = "ES256"
AUDIENCE = "cashflow-api"
# 6.6c: our staff's tokens carry ANOTHER audience, so no tenant endpoint accepts one (they
# verify `cashflow-api`) and no platform endpoint accepts a tenant user's token.
PLATFORM_AUDIENCE = "cashflow-platform"
PLATFORM_REQUIRED_CLAIMS = ("iss", "aud", "sub", "prole", "iat", "exp", "jti")
# P3-22a: a correct staff password gives only this "MFA pending" token: a third audience
# that no endpoint accepts except the MFA steps (enrol, verify, recovery code), for 5 min.
MFA_AUDIENCE = "cashflow-platform-mfa"
MFA_REQUIRED_CLAIMS = ("iss", "aud", "sub", "iat", "exp", "jti")
MFA_TOKEN_TTL = dt.timedelta(minutes=5)
ACCESS_TOKEN_TTL = dt.timedelta(minutes=15)
REFRESH_TOKEN_TTL = dt.timedelta(days=7)
# Tolerated clock difference between the pod that signs and the pod that verifies.
CLOCK_LEEWAY = dt.timedelta(seconds=30)
REQUIRED_CLAIMS = ("iss", "aud", "sub", "tid", "role", "iat", "exp", "jti")


class InvalidTokenError(Exception):
    """Any reason a token is not accepted. Callers answer 401 and never say which reason."""


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    jti: str
    expires_at: dt.datetime


@dataclass(frozen=True, slots=True)
class PlatformClaims:
    platform_user_id: uuid.UUID
    role: PlatformRole


class TokenIssuer:
    """Signs and verifies access tokens with one key. Built once per process."""

    def __init__(self, key: SigningKey, issuer: str) -> None:
        self._key = key
        self._issuer = issuer
        # kid -> public key. One entry today; a rotation adds the next key here first, so
        # tokens signed by either key verify while the old ones expire (15 minutes).
        self._verify_keys = {key.kid: key.public_key}

    def issue_access_token(
        self, *, user_id: uuid.UUID, tenant_id: uuid.UUID, role: Role, now: dt.datetime
    ) -> str:
        claims = {
            "iss": self._issuer,
            "aud": AUDIENCE,
            "sub": str(user_id),
            "tid": str(tenant_id),
            "role": role.value,
            "iat": int(now.timestamp()),
            "exp": int((now + ACCESS_TOKEN_TTL).timestamp()),
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(
            claims, self._key.private_key, algorithm=ALGORITHM, headers={"kid": self._key.kid}
        )

    def verify_access_token(self, token: str) -> AccessClaims:
        try:
            header = jwt.get_unverified_header(token)
            public_key = self._verify_keys.get(str(header.get("kid")))
            if public_key is None:
                raise InvalidTokenError("unknown kid")
            # `algorithms` is fixed: the token's own "alg" header is never trusted, which
            # blocks the classic "alg: none" and RS/HS confusion attacks.
            claims: dict[str, Any] = jwt.decode(
                token,
                public_key,
                algorithms=[ALGORITHM],
                audience=AUDIENCE,
                issuer=self._issuer,
                leeway=CLOCK_LEEWAY,
                options={"require": list(REQUIRED_CLAIMS)},
            )
            return AccessClaims(
                user_id=uuid.UUID(claims["sub"]),
                tenant_id=uuid.UUID(claims["tid"]),
                role=Role(claims["role"]),
                jti=str(claims["jti"]),
                expires_at=dt.datetime.fromtimestamp(claims["exp"], tz=dt.UTC),
            )
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InvalidTokenError(type(exc).__name__) from exc

    # ------------------------------------------------------------- platform staff (6.6c)
    def issue_platform_token(
        self, *, platform_user_id: uuid.UUID, role: PlatformRole, now: dt.datetime
    ) -> str:
        """No `tid` and no tenant `role`: the claim is `prole`, so even a verifier that forgot
        the audience could not read a tenant role out of it."""
        claims = {
            "iss": self._issuer,
            "aud": PLATFORM_AUDIENCE,
            "sub": str(platform_user_id),
            "prole": role.value,
            "iat": int(now.timestamp()),
            "exp": int((now + ACCESS_TOKEN_TTL).timestamp()),
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(
            claims, self._key.private_key, algorithm=ALGORITHM, headers={"kid": self._key.kid}
        )

    def verify_platform_token(self, token: str) -> PlatformClaims:
        try:
            header = jwt.get_unverified_header(token)
            public_key = self._verify_keys.get(str(header.get("kid")))
            if public_key is None:
                raise InvalidTokenError("unknown kid")
            claims: dict[str, Any] = jwt.decode(
                token,
                public_key,
                algorithms=[ALGORITHM],
                audience=PLATFORM_AUDIENCE,
                issuer=self._issuer,
                leeway=CLOCK_LEEWAY,
                options={"require": list(PLATFORM_REQUIRED_CLAIMS)},
            )
            return PlatformClaims(
                platform_user_id=uuid.UUID(claims["sub"]), role=PlatformRole(claims["prole"])
            )
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InvalidTokenError(type(exc).__name__) from exc

    # ------------------------------------------------------- staff MFA pending (P3-22a)
    def issue_mfa_token(self, *, platform_user_id: uuid.UUID, now: dt.datetime) -> str:
        """No role claim at all: the token proves a password, nothing else."""
        claims = {
            "iss": self._issuer,
            "aud": MFA_AUDIENCE,
            "sub": str(platform_user_id),
            "iat": int(now.timestamp()),
            "exp": int((now + MFA_TOKEN_TTL).timestamp()),
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(
            claims, self._key.private_key, algorithm=ALGORITHM, headers={"kid": self._key.kid}
        )

    def verify_mfa_token(self, token: str) -> uuid.UUID:
        """The staff member's id, or InvalidTokenError (expired, another audience, forged)."""
        try:
            header = jwt.get_unverified_header(token)
            public_key = self._verify_keys.get(str(header.get("kid")))
            if public_key is None:
                raise InvalidTokenError("unknown kid")
            claims: dict[str, Any] = jwt.decode(
                token,
                public_key,
                algorithms=[ALGORITHM],
                audience=MFA_AUDIENCE,
                issuer=self._issuer,
                leeway=CLOCK_LEEWAY,
                options={"require": list(MFA_REQUIRED_CLAIMS)},
            )
            return uuid.UUID(claims["sub"])
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InvalidTokenError(type(exc).__name__) from exc

    def jwks(self) -> dict[str, list[dict[str, str]]]:
        """The public keys for `/.well-known/jwks.json` (RFC 7517)."""
        return {
            "keys": [
                public_jwk(pub) | {"kid": kid, "use": "sig", "alg": ALGORITHM}
                for kid, pub in self._verify_keys.items()
            ]
        }


def hash_refresh_token(token: str) -> str:
    """What the database stores. SHA-256 is enough here (no salt, no Argon2): the token is
    32 random bytes, so there is nothing to guess, unlike a password."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_refresh_token() -> tuple[str, str]:
    """A new refresh token and its hash: `(token for the cookie, hash for the database)`."""
    token = secrets.token_urlsafe(32)
    return token, hash_refresh_token(token)
