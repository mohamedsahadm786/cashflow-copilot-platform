"""Time-based one-time passwords for platform staff (fix list P3-22a, ADR-045).

TOTP = HOTP (RFC 4226) over a counter that is the number of 30-second steps since 1970
(RFC 6238). Values are the ones every authenticator app supports (Google Authenticator,
Microsoft Authenticator, 1Password, Authy): HMAC-SHA1, 6 digits, 30 s, a 160-bit secret
(RFC 4226 section 4 asks for at least 128 bits and recommends 160).

    counter = floor(unix_time / 30)
    mac     = HMAC-SHA1(secret, counter as 8 big-endian bytes)       20 bytes
    offset  = mac[19] & 0x0F                                          0..15
    number  = mac[offset:offset+4] as big-endian int, top bit cleared 31 bits
    code    = number mod 10^6, zero-padded to 6 digits

Checking a code (RFC 6238 section 5.2): the current step and one step either side are
accepted (a phone clock a little off, a code typed as it changes), and **a step already
accepted for this person is never accepted again** (the caller stores the last one). The
recovery codes live here too: 10 per person, 10 characters each from an alphabet without
look-alikes (no 0/O, no 1/I), shown as `XXXXX-XXXXX`, about 50 bits each.

Pure functions only: no database, no clock (the caller passes the time).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
SECRET_BYTES = 20  # 160 bits
WINDOW = 1  # steps accepted either side of the current one
ISSUER = "Cashflow Copilot"
RECOVERY_CODES = 10
RECOVERY_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 32 symbols: 5 bits each
RECOVERY_LENGTH = 10
_CODE = re.compile(r"^[0-9]{6}$")


def new_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def to_base32(secret: bytes) -> str:
    """What the person types into the app: RFC 4648 base32 without the `=` padding (the
    Key URI format leaves it out; 20 bytes give exactly 32 characters anyway)."""
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def from_base32(text: str) -> bytes:
    clean = text.replace(" ", "").upper()
    return base64.b32decode(clean + "=" * (-len(clean) % 8))


def hotp(secret: bytes, counter: int, digits: int = DIGITS) -> str:
    """RFC 4226 section 5.3 (dynamic truncation). `digits` 8 only for the RFC test vectors."""
    mac = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


def step_at(unix_time: float) -> int:
    return int(unix_time // STEP_SECONDS)


def totp(secret: bytes, unix_time: float, digits: int = DIGITS) -> str:
    return hotp(secret, step_at(unix_time), digits)


def clean_code(code: str) -> str:
    """ "123 456" and "123-456" are typed too."""
    return code.replace(" ", "").replace("-", "")


def matching_step(secret: bytes, code: str, unix_time: float, last_step: int | None) -> int | None:
    """The step the code belongs to, or None. Steps at or before `last_step` are refused
    (RFC 6238 section 5.2: a one-time password is used once). Every candidate is compared
    in constant time, so the time taken doesn't say which step nearly matched."""
    code = clean_code(code)
    if not _CODE.match(code):
        return None
    now = step_at(unix_time)
    found: int | None = None
    for step in range(now - WINDOW, now + WINDOW + 1):
        if step < 0 or (last_step is not None and step <= last_step):
            continue
        if hmac.compare_digest(hotp(secret, step), code) and found is None:
            found = step
    return found


def otpauth_uri(email: str, secret_b32: str) -> str:
    """The Key URI an authenticator app reads (the Google Authenticator "Key Uri Format"):
    `otpauth://totp/<issuer>:<account>?secret=...&issuer=...&algorithm=SHA1&digits=6&period=30`."""
    label = quote(f"{ISSUER}:{email}", safe=":@")
    return (
        f"otpauth://totp/{label}?secret={secret_b32}&issuer={quote(ISSUER)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


# ---------------------------------------------------------------- recovery codes
def new_recovery_codes() -> list[str]:
    codes: list[str] = []
    while len(codes) < RECOVERY_CODES:
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH))
        code = f"{raw[:5]}-{raw[5:]}"
        if code not in codes:
            codes.append(code)
    return codes


def clean_recovery_code(text: str) -> str | None:
    """Upper case, the dash and spaces dropped; None when it can't be a recovery code."""
    raw = re.sub(r"[\s-]", "", text).upper()
    if len(raw) != RECOVERY_LENGTH or any(ch not in RECOVERY_ALPHABET for ch in raw):
        return None
    return f"{raw[:5]}-{raw[5:]}"
