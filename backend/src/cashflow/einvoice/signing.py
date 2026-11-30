"""Standard Webhooks signatures (spec v1.0.0, github.com/standard-webhooks; ADR-029).

    webhook-id:         msg_2Kd…            the message id; the same on every retry
    webhook-timestamp:  1764590400          Unix seconds, when it was sent
    webhook-signature:  v1,<base64> [v1,<base64> …]   space-separated: one per active secret

    signed content = "{webhook-id}.{webhook-timestamp}.{raw body}"
    signature      = base64(HMAC-SHA256(secret bytes, signed content))
    secret         = "whsec_" + base64(24..64 random bytes)

Checks, in order (each failure is the same `SignatureError`, no detail to the caller):
1. all three headers present and short; the timestamp an integer;
2. **the timestamp within 5 minutes of our clock, both directions** (the spec says "some
   allowable tolerance"; 5 minutes is the reference libraries' value and the 1 Dec 2026
   decision); the clock is injected (`now`), never read from the request;
3. any `v1` signature in the header equals the HMAC under **any** of our active secrets
   (rotation: the old and the new secret both valid for a while; at most 2), compared in
   constant time (`hmac.compare_digest`). Other versions (`v1a`, `v2a`: asymmetric) are
   skipped, not errors.

Idempotency (the receipt per `webhook-id`) is the caller's job: a valid signature proves who
sent it, not that it's new; within the 5 minutes an attacker can replay a captured request.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

PREFIX = "whsec_"
TOLERANCE_S = 5 * 60
MAX_SECRETS = 2
MIN_KEY_BYTES, MAX_KEY_BYTES = 24, 64
MAX_ID = 200  # characters of webhook-id we accept (our receipts column holds 200)
MAX_SIGNATURE_HEADER = 2_000


class SignatureError(Exception):
    """Missing headers, a stale or future timestamp, or no matching signature."""


def new_secret(n_bytes: int = 32) -> str:
    """A fresh signing secret (32 random bytes = 256 bits)."""
    return PREFIX + base64.b64encode(secrets.token_bytes(n_bytes)).decode()


def secret_key(secret: str) -> bytes:
    """The HMAC key of a `whsec_…` secret. Refuses anything else (a typo'd secret must fail
    loudly at connect time, not silently verify nothing)."""
    if not secret.startswith(PREFIX):
        raise ValueError("a webhook secret starts with whsec_")
    try:
        key = base64.b64decode(secret[len(PREFIX) :], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("a webhook secret is whsec_ + base64") from None
    if not MIN_KEY_BYTES <= len(key) <= MAX_KEY_BYTES:
        raise ValueError(f"a webhook secret is {MIN_KEY_BYTES}-{MAX_KEY_BYTES} bytes")
    return key


def sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    """One `v1,<base64>` signature."""
    content = f"{msg_id}.{timestamp}.".encode() + body
    digest = hmac.new(secret_key(secret), content, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


def headers(secrets_: Sequence[str], msg_id: str, timestamp: int, body: bytes) -> dict[str, str]:
    """The three headers a sender adds (one signature per secret it signs with)."""
    return {
        "webhook-id": msg_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": " ".join(sign(s, msg_id, timestamp, body) for s in secrets_),
    }


@dataclass(frozen=True, slots=True)
class Verified:
    msg_id: str
    timestamp: int
    secret_index: int  # which of our secrets matched (0 = the newest)


def verify(
    secrets_: Sequence[str], header_values: Mapping[str, str], body: bytes, *, now: float
) -> Verified:
    if not 1 <= len(secrets_) <= MAX_SECRETS:
        raise SignatureError("no secret")  # a misconfigured connection verifies nothing
    msg_id = header_values.get("webhook-id", "")
    stamp = header_values.get("webhook-timestamp", "")
    signatures = header_values.get("webhook-signature", "")
    if not msg_id or len(msg_id) > MAX_ID or not stamp or not signatures:
        raise SignatureError("missing headers")
    if len(signatures) > MAX_SIGNATURE_HEADER or not stamp.isdigit() or len(stamp) > 12:
        raise SignatureError("malformed headers")
    timestamp = int(stamp)
    if abs(now - timestamp) > TOLERANCE_S:
        raise SignatureError("timestamp outside the window")
    content = f"{msg_id}.{timestamp}.".encode() + body
    expected = [hmac.new(secret_key(s), content, hashlib.sha256).digest() for s in secrets_]
    for part in signatures.split(" "):
        version, _, value = part.partition(",")
        if version != "v1" or not value:
            continue
        try:
            given = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            continue
        for index, want in enumerate(expected):
            if hmac.compare_digest(want, given):
                return Verified(msg_id, timestamp, index)
    raise SignatureError("no matching signature")
