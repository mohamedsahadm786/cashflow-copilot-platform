"""PKCE, S256 only (RFC 7636; OAuth 2.1 §4.1.1; the MCP spec: clients MUST use S256).

    challenge = BASE64URL(SHA256(verifier))      no padding, 43 characters

`plain` is refused at the authorization request: it would send the secret itself through
the browser. The verifier is 43-128 characters of `[A-Za-z0-9-._~]` (RFC 7636 §4.1); the
comparison is constant-time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re

METHOD = "S256"
_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")


def challenge_of(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def valid_challenge(challenge: str | None) -> bool:
    return challenge is not None and bool(_CHALLENGE.match(challenge))


def verify(verifier: str | None, challenge: str) -> bool:
    if verifier is None or not _VERIFIER.match(verifier):
        return False
    return hmac.compare_digest(challenge_of(verifier), challenge)
