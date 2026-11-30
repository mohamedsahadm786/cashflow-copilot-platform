"""The SSO login's short-lived cookie (phase 2.7): what `start` must remember for `callback`.

    {"p": "entra", "slug": "rimalcrest", "s": state, "n": nonce, "v": pkce verifier, "exp": ...}

Sealed with AES-256-GCM (SSO_FLOW_KEY), so the browser can neither read the PKCE verifier
nor change the tenant or the provider; any change fails decryption. No server-side session:
any API replica can finish a login that another one started.

- Lives **10 minutes** (RFC 6749 §4.1.2: authorization codes expire within 10 minutes; a
  login that takes longer starts again) and is cleared by the callback, used or not.
- `SameSite=Lax`: the callback is a top-level GET from Microsoft or Google, a cross-site
  navigation that `Strict` would strip the cookie from. `HttpOnly; Secure`, path limited to
  `/api/v1/auth/sso`.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import time
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FLOW_COOKIE = "__Secure-sso-flow"
FLOW_PATH = "/api/v1/auth/sso"
FLOW_TTL_S = 10 * 60
_AAD = b"cashflow sso flow v1"  # a sealed value from another use of the key can't pass here


class FlowError(Exception):
    pass


def load_key(encoded: str) -> bytes:
    key = base64.b64decode(encoded)
    if len(key) != 32:
        raise ValueError("SSO_FLOW_KEY must be 32 bytes (base64)")
    return key


def seal(
    key: bytes,
    payload: dict[str, Any],
    now: float | None = None,
    *,
    aad: bytes = _AAD,
    ttl_s: int = FLOW_TTL_S,
) -> str:
    """`aad` names the use (4.4: the MCP consent request has its own), so a value sealed for
    one use never unseals as another even with the same key."""
    body = payload | {"exp": int((now if now is not None else time.time()) + ttl_s)}
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, json.dumps(body).encode(), aad)
    return base64.urlsafe_b64encode(nonce + sealed).decode().rstrip("=")


def unseal(
    key: bytes, token: str, now: float | None = None, *, aad: bytes = _AAD
) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        body: dict[str, Any] = json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], aad))
    except (InvalidTag, ValueError, binascii.Error, json.JSONDecodeError):
        raise FlowError("tampered or not ours") from None
    if body.get("exp", 0) < (now if now is not None else time.time()):
        raise FlowError("expired")
    return body
