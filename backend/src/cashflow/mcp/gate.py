"""The MCP endpoint's door (4.4, ADR-030): everything checked before the SDK sees a message.

In this order, for every request to the MCP endpoint (`/mcp`):

1. **Origin** (Streamable HTTP, 2026-07-28: "MUST validate the Origin header"; DNS rebinding):
   present and not allowed → 403. Absent (Claude Code, any non-browser client) → fine.
2. **Method**: POST only. GET and DELETE → 405 (no server-to-client stream, no sessions: the
   2026-07-28 transport removed both, and our server is stateless for the older one too).
3. **Bearer token** (RFC 6750, OAuth 2.1 §5.2): an MCP access token for **this** resource
   (`aud` = our canonical URI, `typ` = at+jwt). Missing → 401 with
   `WWW-Authenticate: Bearer resource_metadata="…", scope="mcp:read mcp:propose"` (RFC 9728
   §5.1: how a client finds our authorization server); bad → the same + `error="invalid_token"`.
   An API token (`aud` = cashflow-api) is refused here; nothing is forwarded anywhere.
4. **The grant is still live** (one indexed read): not revoked, the user active and unlocked,
   still in the token's role, the tenant active. Else 401: revocation acts at once.
5. **Rate limit** A6 per user + client, then A2 per tenant (our Redis token buckets) → 429.
6. **Body** at most 256 KB (413); then a `tools/call` of a propose tool without the
   `mcp:propose` scope, by a role that could have it → 403 `insufficient_scope` (the spec's
   step-up: the client asks the person again). A role that can't propose gets the tool's own
   refusal instead (asking again would not help).

Then the principal is set for the tools and the request goes on, body replayed, to the SDK.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cashflow.auth.tokens import InvalidTokenError
from cashflow.mcp.principal import McpPrincipal, current
from cashflow.oauth import scopes as sc
from cashflow.oauth.tokens import McpTokenIssuer
from cashflow.observability import context as log_context
from cashflow.ratelimit import RateLimitedError

log = logging.getLogger(__name__)

MAX_BODY = 256 * 1024
PROPOSE_TOOLS = frozenset({"propose_reminder"})

GrantCheck = Callable[[McpPrincipal], Awaitable[bool]]
Limiter = Callable[[McpPrincipal], Awaitable[None]]


async def _send(
    send: Send, status: int, body: dict[str, Any], headers: Sequence[tuple[str, str]] = ()
) -> None:
    raw = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(raw)).encode()),
                (b"cache-control", b"no-store"),
                *((k.lower().encode(), v.encode()) for k, v in headers),
            ],
        }
    )
    await send({"type": "http.response.body", "body": raw})


def _rpc_error(code: int, message: str) -> dict[str, Any]:
    """A JSON-RPC error with no id (the transport spec allows it on these HTTP errors)."""
    return {"jsonrpc": "2.0", "error": {"code": code, "message": message}}


class McpGate:
    def __init__(
        self,
        app: ASGIApp,
        *,
        path: str,
        verifier: McpTokenIssuer,
        metadata_url: str,
        allowed_origins: Sequence[str],
        grant_check: GrantCheck,
        limiter: Limiter,
    ) -> None:
        self.app, self.path = app, path.rstrip("/") or "/"
        self._verifier, self._metadata_url = verifier, metadata_url
        self._origins = {o.rstrip("/") for o in allowed_origins}
        self._grant_check, self._limiter = grant_check, limiter

    def challenge(self, error: str | None = None, scope: str | None = None) -> str:
        parts = [f'resource_metadata="{self._metadata_url}"']
        parts.append(f'scope="{scope or sc.render(sc.SUPPORTED)}"')
        if error is not None:
            parts.insert(0, f'error="{error}"')
        return "Bearer " + ", ".join(parts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["path"].rstrip("/") or "/") != self.path:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)

        # 1. Origin
        origin = headers.get("origin")
        if origin is not None and origin.rstrip("/") not in self._origins:
            log.warning("mcp request refused: origin not allowed")
            await _send(send, 403, _rpc_error(-32600, "Origin not allowed"))
            return
        # 2. Method
        if scope["method"] != "POST":
            await _send(send, 405, _rpc_error(-32600, "Method not allowed"), [("allow", "POST")])
            return
        # 3. Token
        auth = headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            await _send(
                send,
                401,
                {"error": "invalid_request", "error_description": "Authentication required"},
                [("www-authenticate", self.challenge())],
            )
            return
        try:
            claims = self._verifier.verify(token.strip())
        except InvalidTokenError:
            await self._unauthorized(send, "The access token is not valid for this server")
            return
        who = McpPrincipal(
            user_id=claims.user_id,
            tenant_id=claims.tenant_id,
            role=claims.role,
            client_id=claims.client_id,
            scopes=frozenset(claims.scopes),
            grant_id=claims.grant_id,
        )
        with log_context.bound(tenant_id=str(who.tenant_id), user_id=str(who.user_id)):
            # 4. The grant
            if not await self._grant_check(who):
                await self._unauthorized(send, "Access was revoked; authorize again")
                return
            # 5. Rate limit
            try:
                await self._limiter(who)
            except RateLimitedError as exc:
                await _send(
                    send,
                    429,
                    _rpc_error(-32000, "Too many requests"),
                    [("retry-after", str(max(exc.decision.retry_after, 1)))],
                )
                return
            # 6. Body + step-up
            body = await self._body(scope, receive, send)
            if body is None:
                return
            needed = self._step_up(body, who)
            if needed is not None:
                await _send(
                    send,
                    403,
                    {
                        "error": "insufficient_scope",
                        "error_description": f"This tool needs the {needed} scope",
                    },
                    [
                        (
                            "www-authenticate",
                            self.challenge("insufficient_scope", sc.render(sc.SUPPORTED)),
                        )
                    ],
                )
                return
            token_var = current.set(who)
            try:
                await self.app(scope, _replay(body, receive), send)
            finally:
                current.reset(token_var)

    async def _unauthorized(self, send: Send, description: str) -> None:
        await _send(
            send,
            401,
            {"error": "invalid_token", "error_description": description},
            [("www-authenticate", self.challenge("invalid_token"))],
        )

    @staticmethod
    async def _body(scope: Scope, receive: Receive, send: Send) -> bytes | None:
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_BODY:
            await _send(send, 413, _rpc_error(-32600, "Request body too large"))
            return None
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            part = message.get("body", b"")
            size += len(part)
            if size > MAX_BODY:
                await _send(send, 413, _rpc_error(-32600, "Request body too large"))
                return None
            chunks.append(part)
            if not message.get("more_body", False):
                return b"".join(chunks)

    @staticmethod
    def _step_up(body: bytes, who: McpPrincipal) -> str | None:
        """The scope a propose tool call lacks, when the person could grant it; else None
        (the SDK then answers malformed JSON itself, and the tool refuses a role)."""
        try:
            message = json.loads(body)
        except ValueError:
            return None
        if not isinstance(message, dict) or message.get("method") != "tools/call":
            return None
        params = message.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        if name not in PROPOSE_TOOLS:
            return None
        if sc.PROPOSE in who.scopes or not sc.role_allows(who.role, sc.PROPOSE):
            return None
        return sc.PROPOSE


def _replay(body: bytes, receive: Receive) -> Receive:
    """The body once, then the real channel (so a client that goes away is still seen: the
    transport treats a closed stream as a cancellation)."""
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay
