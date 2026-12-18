"""The OAuth clients allowed to ask for MCP access (4.4, ADR-030; 6.6c, ADR-043).

The MCP authorization spec (2026-07-28) lists the ways a client gets a client id, in the
order a client tries them: **pre-registration**, Client ID Metadata Documents (SHOULD) and
Dynamic Client Registration (deprecated in 2026-07-28, kept for compatibility). We build:

- **pre-registration** (4.4): `MCP_OAUTH_CLIENTS`, `client_id=uri[|uri...]`. The defaults are
  Claude Code (loopback, fixed port), `claude-ai` (Claude's documented callback
  `https://claude.ai/api/mcp/auth_callback`, claude.com/docs/connectors/building/
  authentication) and `chatgpt` (ChatGPT's stable callback
  `https://chatgpt.com/connector_platform_oauth_redirect`, developers.openai.com/apps-sdk/
  build/auth). A pre-registered client is public (PKCE) unless `MCP_CLIENT_SECRET_HASHES`
  gives it a secret's SHA-256: then it is confidential and must authenticate at the token
  endpoint (client_secret_post or client_secret_basic).
- **Dynamic Client Registration** (6.6c, RFC 7591): `POST /api/v1/oauth/register`, only for
  https redirect URIs on `MCP_DCR_ALLOWED_REDIRECT_HOSTS` (default claude.ai, chatgpt.com).
  Both Claude ("Automatic registration (DCR)") and ChatGPT ("DCR is still supported")
  register this way when the server offers no CIMD. Stored in `mcp_clients`.
- CIMD is **not built** (ADR-043): it means fetching a URL the client names, from our
  server; DCR restricted to two hosts covers both apps without that fetch.

Redirect URIs are compared character for character (OAuth 2.1 §4.1.1, the MCP spec's exact
redirect URIs); only `https://` or a loopback `http://` URI is accepted, without query or
fragment. Each client belongs to an **app** (`AiApp`), the unit of a company's switch.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from cashflow.db.enums import AiApp

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
KNOWN_NAMES = {
    "cashflow-claude-code": "Claude Code",
    "claude-ai": "Claude",
    "chatgpt": "ChatGPT",
}
KNOWN_APPS = {
    "cashflow-claude-code": AiApp.CLAUDE_CODE,
    "claude-ai": AiApp.CLAUDE_AI,
    "chatgpt": AiApp.CHATGPT,
}
APP_HOSTS = {
    "claude.ai": AiApp.CLAUDE_AI,
    "claude.com": AiApp.CLAUDE_AI,
    "chatgpt.com": AiApp.CHATGPT,
    "chat.openai.com": AiApp.CHATGPT,
}
APP_NAMES = {
    AiApp.CLAUDE_CODE: "Claude Code",
    AiApp.CLAUDE_AI: "Claude (claude.ai, Desktop, mobile)",
    AiApp.CHATGPT: "ChatGPT",
    AiApp.OTHER: "Other registered AI apps",
}
MAX_CLIENT_ID = 100
AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")


class ClientConfigError(ValueError):
    pass


def secret_hash(secret: str) -> str:
    """32+ random bytes: SHA-256 is enough (nothing to guess, as a refresh token)."""
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class OAuthClient:
    client_id: str
    name: str  # shown on the consent screen
    redirect_uris: tuple[str, ...]
    app: AiApp = AiApp.OTHER
    secret_sha256: str | None = field(default=None, repr=False)
    registered: bool = False  # True: came through DCR

    @property
    def redirect_uri(self) -> str:
        """The first (for a one-URI client, the) redirect URI."""
        return self.redirect_uris[0]

    @property
    def confidential(self) -> bool:
        return self.secret_sha256 is not None

    def accepts(self, uri: str | None) -> bool:
        return uri is not None and uri in self.redirect_uris

    def secret_matches(self, secret: str | None) -> bool:
        if self.secret_sha256 is None or not secret:
            return False
        return hmac.compare_digest(secret_hash(secret), self.secret_sha256)


def redirect_host(uri: str) -> str:
    """The MCP spec: the consent screen MUST show the redirect URI's host."""
    return urlsplit(uri).netloc


def is_loopback(uri: str) -> bool:
    return urlsplit(uri).hostname in LOOPBACK_HOSTS


def app_for(client_id: str, uris: tuple[str, ...]) -> AiApp:
    if client_id in KNOWN_APPS:
        return KNOWN_APPS[client_id]
    apps = {APP_HOSTS.get((urlsplit(u).hostname or "").lower(), AiApp.OTHER) for u in uris}
    return apps.pop() if len(apps) == 1 else AiApp.OTHER


def _check_redirect(uri: str) -> str:
    parts = urlsplit(uri)
    if parts.fragment or parts.query:
        raise ClientConfigError(f"redirect URI {uri!r}: no query or fragment allowed")
    if parts.scheme == "https" and parts.netloc:
        return uri
    if parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS:
        return uri
    raise ClientConfigError(f"redirect URI {uri!r}: must be https:// or http on loopback")


def check_registered_redirect(uri: str, allowed_hosts: tuple[str, ...]) -> str:
    """DCR: https only, the host exactly one of the allowed AI-app hosts, no userinfo, no
    explicit port, no query or fragment."""
    parts = urlsplit(uri)
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or parts.port is not None
        or parts.query
        or parts.fragment
        or len(uri) > 500
    ):
        raise ClientConfigError("redirect URIs must be plain https URLs")
    if host not in allowed_hosts:
        raise ClientConfigError(f"redirect host {host!r} is not an allowed AI app")
    return uri


def parse_clients(
    entries: list[str], secret_hashes: list[str] | None = None
) -> dict[str, OAuthClient]:
    """`MCP_OAUTH_CLIENTS` (`client_id=uri[|uri]`, comma-separated) + `MCP_CLIENT_SECRET_HASHES`
    (`client_id=<sha256 hex>`) → the registry of pre-registered clients."""
    hashes: dict[str, str] = {}
    for entry in secret_hashes or []:
        client_id, sep, digest = entry.partition("=")
        digest = digest.strip().lower()
        if not sep or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ClientConfigError(f"MCP_CLIENT_SECRET_HASHES entry for {client_id.strip()!r}")
        hashes[client_id.strip()] = digest
    out: dict[str, OAuthClient] = {}
    for entry in entries:
        client_id, sep, uris = entry.partition("=")
        client_id = client_id.strip()
        listed = tuple(u.strip() for u in uris.split("|") if u.strip())
        if not sep or not client_id or not listed:
            raise ClientConfigError(f"MCP_OAUTH_CLIENTS entry {entry!r}: use client_id=uri")
        if len(client_id) > MAX_CLIENT_ID or not client_id.replace("-", "").isalnum():
            raise ClientConfigError(f"client id {client_id!r}: letters, digits and '-' only")
        if client_id.startswith("dcr-"):
            raise ClientConfigError(f"client id {client_id!r}: 'dcr-' is for registered clients")
        if client_id in out:
            raise ClientConfigError(f"client id {client_id!r} listed twice")
        checked = tuple(_check_redirect(u) for u in listed)
        out[client_id] = OAuthClient(
            client_id,
            KNOWN_NAMES.get(client_id, client_id),
            checked,
            app_for(client_id, checked),
            hashes.get(client_id),
        )
    unknown = sorted(set(hashes) - set(out))
    if unknown:
        raise ClientConfigError(f"MCP_CLIENT_SECRET_HASHES names unknown clients: {unknown}")
    return out
