"""Where the browser goes back to after signing in (Demo 4 finding 1, 2 Dec 2026).

An MCP client opens `/api/v1/oauth/authorize` → our consent page → not signed in → the sign-in
page. After signing in, the person must land back on `/oauth/consent?request=…`, not on the
dashboard. The page that sends someone to sign in passes its own path as `next`; the SSO start
keeps it in the sealed flow cookie and the callback sends the browser there.

`next` is attacker-controlled (anyone can craft a sign-in link), so it is an **open-redirect**
risk (OWASP "Unvalidated Redirects and Forwards"; CWE-601). Only a same-origin relative path
that starts with one of our own pages passes; anything else is dropped (the default landing
page is used):

    "/oauth/consent?request=abc"    → kept
    "/collections/1f0e…"            → kept
    "https://evil.example/"         → None (absolute URL)
    "//evil.example/x"              → None (scheme-relative: the browser adds https:)
    "/\\evil.example"               → None (browsers treat "\\" like "/")
    "/%2F%2Fevil.example"           → None (an encoded "/" or "\\" anywhere)
    "/login?next=…"                 → None (not a page we return to)

The frontend has the same rule (`frontend/src/returnPath.ts`); the backend re-checks because
the SSO start is a plain GET anyone can call.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

MAX_LENGTH = 2048
# The pages a sign-in may return to (the first path segment). Not /login, not /api.
ALLOWED_PREFIXES: tuple[str, ...] = (
    "/oauth/consent",
    "/dashboard",
    "/queue",
    "/invoices",
    "/disputes",
    "/inbox",
    "/collections",
    "/audit",
    "/settings",
)
# Control characters, whitespace and backslashes: browsers strip or rewrite them.
_BAD_CHARS = re.compile(r"[\x00-\x20\x7f\\]")
# An encoded "/", "\\" or "%" (double encoding), or an encoded control character.
_BAD_ESCAPES = re.compile(r"%(2f|5c|25|0[0-9a-f]|1[0-9a-f]|7f)", re.IGNORECASE)


def safe_return_path(raw: str | None) -> str | None:
    """`raw` if it is one of our own pages as a relative path, else None."""
    if not raw or len(raw) > MAX_LENGTH:
        return None
    if not raw.startswith("/") or raw.startswith("//"):
        return None
    if _BAD_CHARS.search(raw) or _BAD_ESCAPES.search(raw):
        return None
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return None
    path = parts.path
    if not any(path == p or path.startswith(p + "/") for p in ALLOWED_PREFIXES):
        return None
    if "/../" in path + "/" or "/./" in path + "/":
        return None
    return raw
