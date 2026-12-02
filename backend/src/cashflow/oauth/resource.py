"""The MCP server's identity as an OAuth protected resource (RFC 8707, RFC 9728).

The canonical URI (`MCP_RESOURCE_URL`, e.g. `http://localhost:8001/mcp`) is:
- the `resource` a client must send in the authorization and the token request;
- the `aud` of every access token we issue for it (and the only `aud` the MCP server takes);
- the `resource` field of its Protected Resource Metadata.

Comparison follows the MCP spec: lowercase scheme and host are canonical, but uppercase is
accepted; a trailing slash is ignored; a fragment makes the URI invalid.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

PRM_PATH = "/.well-known/oauth-protected-resource"
AS_METADATA_PATH = "/.well-known/oauth-authorization-server"


def canonical(uri: str) -> str | None:
    """The normalised form, or None when `uri` can't name a resource."""
    parts = urlsplit(uri.strip())
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or parts.fragment:
        return None
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def same_resource(asked: str | None, ours: str) -> bool:
    return asked is not None and canonical(asked) == canonical(ours)


def metadata_url(resource_url: str) -> str:
    """RFC 9728 §3.1: the well-known path inserted before the resource's own path."""
    parts = urlsplit(resource_url)
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, parts.netloc, PRM_PATH + path, "", ""))


def metadata_paths(resource_url: str) -> tuple[str, ...]:
    """Where the MCP process serves the document: the path-inserted URL and the root one
    (the MCP spec's two well-known locations, tried in that order by clients)."""
    path = urlsplit(resource_url).path.rstrip("/")
    return (PRM_PATH + path, PRM_PATH) if path else (PRM_PATH,)


def protected_resource_metadata(
    resource_url: str, issuer: str, scopes: tuple[str, ...]
) -> dict[str, object]:
    return {
        "resource": canonical(resource_url),
        "authorization_servers": [issuer],
        "scopes_supported": list(scopes),
        "bearer_methods_supported": ["header"],
        "resource_name": "Cashflow Copilot",
    }
