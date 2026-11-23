"""A fake OpenID Connect provider for the SSO tests (phase 2.7): Entra or Google, offline.

It serves discovery, its signing keys and a token endpoint through an `httpx2.MockTransport`,
signs real RS256 ID tokens, and checks what a real provider checks: the code is known and
unused, the client secret and redirect URI match, and **SHA256(code_verifier) equals the
code_challenge** the login started with (PKCE). `authorize()` plays the user signing in.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

CLIENT_ID, CLIENT_SECRET = "client-cashflow-test", "secret-for-tests-only"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class _Pending:
    claims: dict[str, Any]
    nonce: str
    challenge: str
    redirect_uri: str
    used: bool = False


@dataclass
class FakeIdp:
    issuer: str  # e.g. https://login.microsoftonline.com/<tid>/v2.0
    key: rsa.RSAPrivateKey = field(default_factory=new_key)
    kid: str = "key-1"
    extra_keys: dict[str, rsa.RSAPrivateKey] = field(default_factory=dict)
    fetches: dict[str, int] = field(default_factory=lambda: {"discovery": 0, "jwks": 0})
    _pending: dict[str, _Pending] = field(default_factory=dict)

    @property
    def discovery_url(self) -> str:
        return f"{self.issuer}/.well-known/openid-configuration"

    # ---------------------------------------------------------------- a user signs in
    def authorize(self, authorization_url: str, claims: dict[str, Any]) -> tuple[str, str]:
        """Returns (code, state), as the provider's redirect to our callback would."""
        query = {k: v[0] for k, v in parse_qs(urlsplit(authorization_url).query).items()}
        assert query["response_type"] == "code" and query["client_id"] == CLIENT_ID
        assert query["code_challenge_method"] == "S256"
        code = "code-" + uuid.uuid4().hex
        self._pending[code] = _Pending(
            claims, query["nonce"], query["code_challenge"], query["redirect_uri"]
        )
        return code, query["state"]

    def sign(
        self,
        claims: dict[str, Any],
        *,
        key: rsa.RSAPrivateKey | None = None,
        kid: str | None = None,
        alg: str = "RS256",
    ) -> str:
        return jwt.encode(claims, key or self.key, algorithm=alg, headers={"kid": kid or self.kid})

    def id_token(self, nonce: str, /, **claims: Any) -> str:
        now = int(time.time())
        body = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "sub": "sub-1",
            "iat": now,
            "exp": now + 3600,
            "nonce": nonce,
        } | claims
        return self.sign(body)

    # ---------------------------------------------------------------- HTTP
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == self.discovery_url:
            self.fetches["discovery"] += 1
            base = self.issuer.rstrip("/")
            return httpx2.Response(
                200,
                json={
                    "issuer": self.issuer,
                    "authorization_endpoint": f"{base}/authorize",
                    "token_endpoint": f"{base}/token",
                    "jwks_uri": f"{base}/keys",
                },
            )
        if url.endswith("/keys"):
            self.fetches["jwks"] += 1
            keys = {self.kid: self.key} | self.extra_keys
            return httpx2.Response(
                200,
                json={
                    "keys": [
                        RSAAlgorithm.to_jwk(k.public_key(), as_dict=True)
                        | {"kid": kid, "use": "sig"}
                        for kid, k in keys.items()
                    ]
                },
            )
        if url.endswith("/token"):
            return self._token(dict(parse_qs(request.content.decode())))
        return httpx2.Response(404)

    def _token(self, form: dict[str, list[str]]) -> httpx2.Response:
        f = {k: v[0] for k, v in form.items()}
        pending = self._pending.get(f.get("code", ""))
        if pending is None or pending.used:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        pending.used = True  # a code works once
        if (f.get("client_id"), f.get("client_secret")) != (CLIENT_ID, CLIENT_SECRET):
            return httpx2.Response(401, json={"error": "invalid_client"})
        if f.get("redirect_uri") != pending.redirect_uri:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        digest = hashlib.sha256(f.get("code_verifier", "").encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != pending.challenge:
            return httpx2.Response(400, json={"error": "invalid_grant"})  # PKCE failed
        token = self.id_token(pending.nonce, **pending.claims)
        return httpx2.Response(
            200,
            content=json.dumps(
                {"id_token": token, "token_type": "Bearer", "access_token": "not-used"}
            ),
            headers={"content-type": "application/json"},
        )


class Router:
    """Several fake providers behind one transport (Entra directories + Google)."""

    def __init__(self, *idps: FakeIdp) -> None:
        self.idps = list(idps)

    def transport(self) -> httpx2.MockTransport:
        def handle(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            for idp in self.idps:
                if url.startswith(idp.issuer.rstrip("/")):
                    return idp._handle(request)
            return httpx2.Response(404)

        return httpx2.MockTransport(handle)
