"""Where a connector may go (6.6c, ADR-043): the SSRF guard for URLs a tenant admin types.

A tenant admin types their ERP's URL in Settings -> Connections, and the API calls it to test
the connection. Without a guard that is a Server-Side Request Forgery (OWASP API7:2023): a URL
like `http://169.254.169.254/latest/meta-data/` (the cloud metadata service) or
`http://10.0.3.7:5432` (our own database) would make OUR server call OUR inside. The rules
(OWASP SSRF Prevention Cheat Sheet, "case 2: the application can send requests to ANY
external IP address or domain name"):

1. scheme `https` only (plain `http` only in dev/test, or for a host the operator listed in
   CONNECTOR_PRIVATE_HOSTS, e.g. the in-cluster demo Odoo);
2. no user name / password in the URL, no fragment; a host name, not a bare IP address
   unless public;
3. **resolve the host and check every address**: each must be globally routable (not
   loopback, private RFC 1918, link-local incl. 169.254.169.254 and the EKS Pod Identity
   agent 169.254.170.23, carrier-grade NAT 100.64/10, unique-local fc00::/7, multicast,
   reserved, unspecified, IPv4-mapped forms of those);
4. our HTTP clients don't follow redirects (a public URL redirecting inward), and have
   connect / read timeouts (the Odoo client: 5 s connect, 30 s total).

Residual risk, stated: DNS can change between this check and the request (DNS rebinding).
The second layer is the network: on Kubernetes the API pod's "internet" egress road
(deploy/helm/cashflow networkPolicy.egress.internet) excludes exactly these private ranges,
so a rebound name still can't reach the inside.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from urllib.parse import urlsplit

Resolver = Callable[[str, int], Awaitable[list[str]]]


class EgressRefusedError(ValueError):
    """The URL may not be called. `code` for the UI; the message never echoes a secret."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=5)
    return sorted({str(info[4][0]) for info in infos})


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # is_global is False for private, loopback, link-local, CGNAT (100.64/10), reserved,
    # documentation and unspecified ranges; multicast is checked on its own.
    return ip.is_global and not ip.is_multicast


async def check_connector_url(
    url: str,
    *,
    allow_http: bool,
    private_hosts: Iterable[str] = (),
    resolver: Resolver = system_resolver,
) -> str:
    """The URL, normalised (no trailing slash), or EgressRefusedError."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    allowed_inside = host in {h.strip().lower() for h in private_hosts if h.strip()}
    if parts.scheme not in ("https", "http") or not host:
        raise EgressRefusedError("bad_url", "Use the full address, e.g. https://erp.example.com")
    if parts.scheme == "http" and not (allow_http or allowed_inside):
        raise EgressRefusedError("https_required", "The address must start with https://")
    if parts.username or parts.password or parts.fragment or parts.query:
        raise EgressRefusedError(
            "bad_url", "The address can't hold a user name, password, query or fragment"
        )
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise EgressRefusedError("bad_url", "The address has an invalid port") from None
    if not allowed_inside:
        try:
            addresses = await resolver(host, port)
        except (OSError, TimeoutError):
            raise EgressRefusedError("unreachable", f"The name {host} doesn't resolve") from None
        if not addresses:
            raise EgressRefusedError("unreachable", f"The name {host} doesn't resolve")
        if not all(is_public(a) for a in addresses):
            raise EgressRefusedError(
                "blocked_address",
                f"{host} points to a private or internal address: only public servers can be"
                " connected",
            )
    return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")
