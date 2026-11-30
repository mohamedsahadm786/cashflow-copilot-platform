"""The OAuth clients allowed to ask for MCP access (4.4, ADR-030).

The MCP authorization spec (2026-07-28) lists three ways for a client to get a client id, in
the order a client tries them: **pre-registration**, Client ID Metadata Documents (SHOULD)
and Dynamic Client Registration (deprecated in 2026-07-28). We build pre-registration only:
the proof client (Claude Code) takes `--client-id` and `--callback-port`, and a short list
of known clients is the smallest attack surface (no URL fetched from the server, no open
registration endpoint). CIMD is the next step (ADR-030, "not built").

Each client is **public** (no secret: a CLI can't keep one; PKCE protects the code) and has
**exactly one** redirect URI, compared character for character (OAuth 2.1 §4.1.1, the MCP
spec's "exact redirect URIs"). Only `https://` or a loopback `http://` URI is accepted.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
KNOWN_NAMES = {"cashflow-claude-code": "Claude Code"}
MAX_CLIENT_ID = 100


class ClientConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class OAuthClient:
    client_id: str
    name: str  # shown on the consent screen
    redirect_uri: str

    @property
    def redirect_host(self) -> str:
        """The MCP spec: the consent screen MUST show the redirect URI's host."""
        return urlsplit(self.redirect_uri).netloc

    @property
    def loopback(self) -> bool:
        return urlsplit(self.redirect_uri).hostname in ("localhost", "127.0.0.1", "::1")


def _check_redirect(uri: str) -> str:
    parts = urlsplit(uri)
    if parts.fragment or parts.query:
        raise ClientConfigError(f"redirect URI {uri!r}: no query or fragment allowed")
    if parts.scheme == "https" and parts.netloc:
        return uri
    if parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"):
        return uri
    raise ClientConfigError(f"redirect URI {uri!r}: must be https:// or http on loopback")


def parse_clients(entries: list[str]) -> dict[str, OAuthClient]:
    """`MCP_OAUTH_CLIENTS` (`client_id=redirect_uri`, comma-separated) → the registry."""
    out: dict[str, OAuthClient] = {}
    for entry in entries:
        client_id, sep, uri = entry.partition("=")
        client_id, uri = client_id.strip(), uri.strip()
        if not sep or not client_id or not uri:
            raise ClientConfigError(f"MCP_OAUTH_CLIENTS entry {entry!r}: use client_id=uri")
        if len(client_id) > MAX_CLIENT_ID or not client_id.replace("-", "").isalnum():
            raise ClientConfigError(f"client id {client_id!r}: letters, digits and '-' only")
        if client_id in out:
            raise ClientConfigError(f"client id {client_id!r} listed twice")
        name = KNOWN_NAMES.get(client_id, client_id)
        out[client_id] = OAuthClient(client_id, name, _check_redirect(uri))
    return out
