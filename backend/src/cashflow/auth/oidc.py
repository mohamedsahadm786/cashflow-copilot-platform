"""OpenID Connect, our side of it (docs/BLUEPRINT.md section 12.2; phase 2.7, agreed with the
user 23 Nov 2026: no OIDC library, the two HTTP calls with `httpx2` and the signature with
PyJWT, which we already use with the algorithm fixed on our side).

    meta = await client.metadata(discovery_url)          # cached 24 h (`MetadataCache`)
    url = authorization_url(meta, client_id, redirect_uri, state, nonce, pkce_challenge(v))
    id_token = await client.exchange_code(meta, client_id, secret, code, redirect_uri, v)
    claims = await client.verify_id_token(meta, id_token, client_id, nonce, issuers)

Every check is from OpenID Connect Core 1.0 §3.1.3.7 (ID token validation) and RFC 9700
(OAuth 2.0 Security BCP):
- **PKCE S256** on every login (RFC 9700: "S256 is the only such method"); verifier = 32
  random bytes, 43 characters (RFC 7636 §4.1).
- **RS256 only**, chosen here, never by the token's header (the `alg: none` and
  HMAC-with-the-public-key forgeries). Entra and Google sign with RS256.
- `iss` one of the expected issuers, `aud` our client id, `azp` (if present) our client id,
  `exp`/`iat` with 30 s leeway (the same as our own tokens), `nonce` = the one we sent.
- **Signing keys** cached up to 24 h; an unknown `kid` refetches them, at most once every
  5 minutes (Microsoft: keys roll with no fixed schedule, emergencies included; the 5-minute
  throttle is from its sample code). 24 h is our judgement.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import secrets
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx2
import jwt

ALGORITHMS = ["RS256"]
CLOCK_LEEWAY = dt.timedelta(seconds=30)
METADATA_TTL_S = 24 * 3600
KID_REFRESH_MIN_S = 5 * 60
HTTP_TIMEOUT_S = 10.0
SCOPE = "openid email profile"


class OidcError(Exception):
    """The provider's answer can't be trusted. The message is for logs, never the user."""


@dataclass(frozen=True, slots=True)
class ProviderMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


def rsa_signing_keys(jwks: Mapping[str, Any]) -> dict[str, jwt.PyJWK]:
    """A JWKS document → its RSA signing keys by `kid` (only those can verify RS256). Also
    used for Google's keys behind the Gmail push (`cashflow.mail.push`)."""
    keys: dict[str, jwt.PyJWK] = {}
    for raw in jwks.get("keys", []):
        if raw.get("kty") != "RSA" or not raw.get("kid") or raw.get("use", "sig") != "sig":
            continue
        try:
            keys[raw["kid"]] = jwt.PyJWK(raw, algorithm="RS256")
        except jwt.PyJWKError:
            continue
    return keys


def random_value() -> str:
    """32 random bytes, base64url: `state`, `nonce` and the PKCE verifier (43 characters)."""
    return secrets.token_urlsafe(32)


def pkce_challenge(verifier: str) -> str:
    """RFC 7636 §4.2, S256: BASE64URL(SHA256(verifier)) without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(
    meta: ProviderMetadata,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    challenge: str,
    extra: Mapping[str, str] | None = None,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **(extra or {}),
    }
    return f"{meta.authorization_endpoint}?{urlencode(params)}"


@dataclass
class _Cached:
    meta: ProviderMetadata
    keys: dict[str, jwt.PyJWK]
    fetched_at: float
    keys_fetched_at: float


@dataclass
class OidcClient:
    """Discovery, signing keys, the code exchange and ID-token checks for any provider."""

    http: httpx2.AsyncClient
    clock: Callable[[], float] = time.monotonic
    _cache: dict[str, _Cached] = field(default_factory=dict)

    async def aclose(self) -> None:
        await self.http.aclose()

    # ---------------------------------------------------------------- metadata + keys
    async def metadata(self, discovery_url: str) -> ProviderMetadata:
        cached = self._cache.get(discovery_url)
        if cached is not None and self.clock() - cached.fetched_at < METADATA_TTL_S:
            return cached.meta
        doc = await self._get_json(discovery_url)
        try:
            meta = ProviderMetadata(
                issuer=str(doc["issuer"]),
                authorization_endpoint=str(doc["authorization_endpoint"]),
                token_endpoint=str(doc["token_endpoint"]),
                jwks_uri=str(doc["jwks_uri"]),
            )
        except KeyError as exc:
            raise OidcError(f"discovery document lacks {exc}") from None
        for url in (meta.authorization_endpoint, meta.token_endpoint, meta.jwks_uri):
            if not url.startswith("https://"):
                raise OidcError(f"discovery gave a non-HTTPS endpoint: {url}")
        now = self.clock()
        self._cache[discovery_url] = _Cached(meta, await self._keys(meta), now, now)
        return meta

    async def _keys(self, meta: ProviderMetadata) -> dict[str, jwt.PyJWK]:
        return rsa_signing_keys(await self._get_json(meta.jwks_uri))

    async def _key_for(self, discovery_url: str, kid: str) -> jwt.PyJWK:
        cached = self._cache.get(discovery_url)
        if cached is None:
            raise OidcError("metadata not loaded")
        if kid not in cached.keys and self.clock() - cached.keys_fetched_at >= KID_REFRESH_MIN_S:
            cached.keys = await self._keys(cached.meta)  # a rolled key (maybe an emergency roll)
            cached.keys_fetched_at = self.clock()
        key = cached.keys.get(kid)
        if key is None:
            raise OidcError(f"unknown signing key {kid!r}")
        return key

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            response = await self.http.get(url, timeout=HTTP_TIMEOUT_S)
            response.raise_for_status()
            data: dict[str, Any] = response.json()
        except (httpx2.HTTPError, json.JSONDecodeError, ValueError) as exc:
            raise OidcError(f"GET {url} failed: {type(exc).__name__}") from None
        return data

    # ---------------------------------------------------------------- the code exchange
    async def exchange_code(
        self,
        meta: ProviderMetadata,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        verifier: str,
    ) -> str:
        """Server to server: the code (useless alone) + the PKCE verifier → the ID token."""
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": verifier,
        }
        try:
            response = await self.http.post(
                meta.token_endpoint,
                data=form,
                headers={"Accept": "application/json"},
                timeout=HTTP_TIMEOUT_S,
            )
            body: dict[str, Any] = response.json()
        except (httpx2.HTTPError, json.JSONDecodeError, ValueError) as exc:
            raise OidcError(f"token endpoint failed: {type(exc).__name__}") from None
        if response.status_code != 200:
            # The provider's error code only (e.g. invalid_grant), never its description.
            raise OidcError(f"token endpoint said {response.status_code} {body.get('error')}")
        id_token = body.get("id_token")
        if not isinstance(id_token, str):
            raise OidcError("token response has no id_token")
        return id_token

    # ---------------------------------------------------------------- the ID token
    async def verify_id_token(
        self,
        discovery_url: str,
        id_token: str,
        client_id: str,
        nonce: str,
        issuers: Collection[str],
    ) -> dict[str, Any]:
        """OIDC Core §3.1.3.7. Returns the claims, or raises OidcError naming the failed check."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise OidcError("not a JWT") from None
        if header.get("alg") not in ALGORITHMS:
            raise OidcError(f"algorithm {header.get('alg')!r} refused")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise OidcError("no kid")
        key = await self._key_for(discovery_url, kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key=key,
                algorithms=ALGORITHMS,  # ours, never the header's
                audience=client_id,
                leeway=CLOCK_LEEWAY,
                options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce"]},
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"ID token refused: {type(exc).__name__}") from None
        if claims["iss"] not in issuers:
            raise OidcError(f"issuer {claims['iss']!r} not expected")
        if "azp" in claims and claims["azp"] != client_id:
            raise OidcError("azp is another client")
        if not secrets.compare_digest(str(claims["nonce"]), nonce):
            raise OidcError("nonce mismatch")
        return claims
