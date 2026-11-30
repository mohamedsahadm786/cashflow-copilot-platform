"""Access tokens for the MCP resource (4.4, ADR-030): audience-bound, short-lived JWTs.

Signed with the same ES256 key as our API's tokens (one key to rotate, one JWKS), but they
can never be mistaken for one another:

| | API token (1.4a) | MCP token (this) |
|---|---|---|
| `typ` header | JWT | `at+jwt` (RFC 9068) |
| `iss` | `JWT_ISSUER` | `MCP_AUTH_ISSUER` (the authorization server's metadata issuer) |
| `aud` | `cashflow-api` | `MCP_RESOURCE_URL` (RFC 8707: the MCP server's canonical URI) |
| extra claims | | `client_id`, `scope`, `gid` (the grant = the consent) |

The API's verifier requires `aud = cashflow-api`, so an MCP token is refused there; this
verifier requires `aud` = the MCP resource **and** `typ = at+jwt`, so an API token is refused
here (tested both ways). The MCP server never forwards a token anywhere (no passthrough).
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

import jwt

from cashflow.auth.keys import SigningKey
from cashflow.auth.tokens import ALGORITHM, CLOCK_LEEWAY, InvalidTokenError
from cashflow.db.enums import Role
from cashflow.oauth.resource import canonical

TOKEN_TYPE = "at+jwt"  # noqa: S105  (RFC 9068 media type, not a secret)
ACCESS_TTL = dt.timedelta(minutes=15)  # as our API's (12.1); the grant is re-checked per call
REQUIRED = ("iss", "aud", "sub", "tid", "role", "client_id", "scope", "gid", "iat", "exp", "jti")


@dataclass(frozen=True, slots=True)
class McpClaims:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    client_id: str
    scopes: tuple[str, ...]
    grant_id: uuid.UUID
    jti: str
    expires_at: dt.datetime


class McpTokenIssuer:
    def __init__(self, key: SigningKey, issuer: str, resource_url: str) -> None:
        audience = canonical(resource_url)
        if audience is None:
            raise ValueError("MCP_RESOURCE_URL is not a valid resource URI")
        self._key, self._issuer, self.audience = key, issuer, audience
        self._verify_keys = {key.kid: key.public_key}

    def issue(
        self,
        *,
        user_id: uuid.UUID,
        tenant_id: uuid.UUID,
        role: Role,
        client_id: str,
        scopes: tuple[str, ...],
        grant_id: uuid.UUID,
        now: dt.datetime,
    ) -> str:
        claims = {
            "iss": self._issuer,
            "aud": self.audience,
            "sub": str(user_id),
            "tid": str(tenant_id),
            "role": role.value,
            "client_id": client_id,
            "scope": " ".join(scopes),
            "gid": str(grant_id),
            "iat": int(now.timestamp()),
            "exp": int((now + ACCESS_TTL).timestamp()),
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(
            claims,
            self._key.private_key,
            algorithm=ALGORITHM,
            headers={"kid": self._key.kid, "typ": TOKEN_TYPE},
        )

    def verify(self, token: str, now: dt.datetime | None = None) -> McpClaims:
        """Raises InvalidTokenError for any reason (the caller answers 401, never why)."""
        try:
            header = jwt.get_unverified_header(token)
            if str(header.get("typ", "")).lower() != TOKEN_TYPE:
                raise InvalidTokenError("not an MCP access token")
            public_key = self._verify_keys.get(str(header.get("kid")))
            if public_key is None:
                raise InvalidTokenError("unknown kid")
            options: Any = {"require": list(REQUIRED)}
            if now is not None:  # an injected clock: the time checks are ours, not PyJWT's
                options |= {"verify_exp": False, "verify_iat": False, "verify_nbf": False}
            claims: dict[str, Any] = jwt.decode(
                token,
                public_key,
                algorithms=[ALGORITHM],
                audience=self.audience,
                issuer=self._issuer,
                leeway=CLOCK_LEEWAY,
                options=options,
            )
            if now is not None:
                leeway = CLOCK_LEEWAY.total_seconds()
                if claims["exp"] + leeway < now.timestamp():
                    raise InvalidTokenError("expired")
                if claims["iat"] - leeway > now.timestamp():
                    raise InvalidTokenError("issued in the future")
            return McpClaims(
                user_id=uuid.UUID(claims["sub"]),
                tenant_id=uuid.UUID(claims["tid"]),
                role=Role(claims["role"]),
                client_id=str(claims["client_id"]),
                scopes=tuple(str(claims["scope"]).split()),
                grant_id=uuid.UUID(claims["gid"]),
                jti=str(claims["jti"]),
                expires_at=dt.datetime.fromtimestamp(claims["exp"], tz=dt.UTC),
            )
        except InvalidTokenError:
            raise
        except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
            raise InvalidTokenError(type(exc).__name__) from exc
