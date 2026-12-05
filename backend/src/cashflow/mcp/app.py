"""The `mcp` process (4.4, ADR-030): Cashflow Copilot as an MCP server over Streamable HTTP.

    make mcp        →  python -m cashflow.mcp   (127.0.0.1:8001; the endpoint is /mcp)

A process of its own (BLUEPRINT 2.1), not a sub-app of the API: an assistant's traffic can't
slow the web app, it can be scaled or switched off alone, and its only way in is the gate.
It costs one more Python process (~100 MB) on the 8 GB laptop; run it only for MCP work.

    /.well-known/oauth-protected-resource/mcp   RFC 9728 metadata (and at the root path)
    /mcp                                        the MCP endpoint: McpGate → the SDK
    /healthz                                    process alive

The SDK runs **stateless** with **JSON responses**: every POST stands alone (no
`Mcp-Session-Id`, nothing to leak or pile up between clients: the class of GHSA-84m7 and
GHSA-jpw9), any replica can answer, and both protocol eras work: 2026-07-28 (per-request
metadata) and the `initialize` handshake of 2025-11-25 and earlier (Claude Code's v1 client).
The SDK's own Host/Origin check (DNS rebinding) stays on as a second layer behind the gate.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from mcp.server.transport_security import TransportSecuritySettings
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from cashflow import __version__
from cashflow.api.middleware import RequestContextMiddleware
from cashflow.auth.keys import load_signing_key
from cashflow.config import Settings, mcp_https_problem
from cashflow.crm.holds import uae_today
from cashflow.mcp.gate import GrantCheck, Limiter, McpGate
from cashflow.mcp.principal import McpPrincipal
from cashflow.mcp.tools import ToolDeps, build_server
from cashflow.oauth import scopes as sc
from cashflow.oauth.resource import (
    metadata_paths,
    metadata_url,
    protected_resource_metadata,
)
from cashflow.oauth.service import grant_is_live
from cashflow.oauth.tokens import McpTokenIssuer
from cashflow.observability.health import Check, postgres_check, run_checks
from cashflow.observability.logs import configure_logging
from cashflow.ratelimit import RateLimiter, Rules

log = logging.getLogger(__name__)
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def allowed_hosts(resource_url: str) -> list[str]:
    """The Host values the SDK's DNS-rebinding check accepts: the resource's own, plus the
    loopback names on the same port for a local server."""
    parts = urlsplit(resource_url)
    hosts = [parts.netloc]
    if parts.hostname in LOOPBACK and parts.port:
        hosts += [f"{h}:{parts.port}" for h in ("127.0.0.1", "localhost", "[::1]")]
    return sorted(set(hosts))


def _redis_ping(redis: Redis) -> Check:
    async def check() -> None:
        await redis.ping()

    return check


def create_mcp_app(
    settings: Settings,
    *,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    grant_check: GrantCheck | None = None,
    limiter: Limiter | None = None,
    today: Callable[[], dt.date] = uae_today,
) -> Starlette:
    """Build the MCP app. Tests pass a sessionmaker, a grant check and a limiter; without them
    the lifespan opens Postgres and Redis like the API does."""
    configure_logging(settings.log_level, "mcp")
    if (problem := mcp_https_problem(settings)) is not None:
        raise RuntimeError(f"the MCP server refuses to start: {problem}")
    key = load_signing_key(settings.jwt_private_key_path, settings.jwt_public_key_path)
    verifier = McpTokenIssuer(
        key, issuer=settings.mcp_auth_issuer, resource_url=settings.mcp_resource_url
    )
    state: dict[str, object] = {}
    rules = Rules.from_settings(settings)

    def sessions() -> async_sessionmaker[AsyncSession]:
        sm = sessionmaker or state.get("sessionmaker")
        if sm is None:  # pragma: no cover - only before the lifespan has run
            raise RuntimeError("the MCP app has no database yet")
        return sm  # type: ignore[return-value]

    deps = ToolDeps(sessions=sessions, today=today)
    server = build_server(deps)
    path = urlsplit(settings.mcp_resource_url).path.rstrip("/") or "/mcp"
    inner = server.streamable_http_app(
        streamable_http_path=path,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts(settings.mcp_resource_url),
            allowed_origins=list(settings.mcp_allowed_origins),
        ),
        host=settings.mcp_host,
    )

    async def default_grant_check(who: McpPrincipal) -> bool:
        return await grant_is_live(sessions(), who.tenant_id, who.grant_id, who.user_id, who.role)

    async def default_limiter(who: McpPrincipal) -> None:
        rl = state.get("limiter")
        if not isinstance(rl, RateLimiter):  # pragma: no cover - before the lifespan
            return
        client = who.client_id[:100]
        await rl.enforce(f"t:{who.tenant_id}:rl:mcp:{who.user_id}:{client}", rules.mcp)
        await rl.enforce(f"t:{who.tenant_id}:rl:tenant", rules.tenant)

    gate = McpGate(
        inner,
        path=path,
        verifier=verifier,
        metadata_url=metadata_url(settings.mcp_resource_url),
        allowed_origins=settings.mcp_allowed_origins,
        grant_check=grant_check or default_grant_check,
        limiter=limiter or default_limiter,
    )
    prm = protected_resource_metadata(
        settings.mcp_resource_url, settings.mcp_auth_issuer, sc.SUPPORTED
    )

    async def resource_metadata(request: Request) -> JSONResponse:
        return JSONResponse(prm, headers={"Cache-Control": "public, max-age=300"})

    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    async def readyz(request: Request) -> JSONResponse:
        """6.2: readiness for Kubernetes: Postgres and Redis answer through this process's
        own clients (the api's /readyz rules: short timeouts, check names only)."""
        checks = state.get("readiness_checks")
        if not isinstance(checks, dict):  # before the lifespan, or a test without stores
            return JSONResponse({"status": "starting"}, status_code=503)
        results = await run_checks(checks)
        if all(v == "ok" for v in results.values()):
            return JSONResponse({"status": "ready", "checks": results})
        return JSONResponse(
            {"status": "not ready", "checks": results},
            status_code=503,
            headers={"Retry-After": "5"},
        )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        engine = None
        redis = None
        if sessionmaker is None:
            engine = create_async_engine(
                settings.database_url.get_secret_value(),
                pool_size=3,
                max_overflow=2,
                pool_pre_ping=True,
                connect_args={"timeout": 5},
            )
            state["sessionmaker"] = async_sessionmaker(engine, expire_on_commit=False)
        if limiter is None:
            redis = Redis.from_url(
                settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
            )
            state["limiter"] = RateLimiter(redis)
        checks: dict[str, Check] = {}
        if engine is not None:
            checks["postgres"] = postgres_check(engine)
        if redis is not None:
            checks["redis"] = _redis_ping(redis)
        if checks:
            state["readiness_checks"] = checks
        async with inner.router.lifespan_context(inner):
            log.info("mcp started", extra={"version": __version__, "path": path})
            try:
                yield
            finally:
                if redis is not None:
                    await redis.aclose()
                if engine is not None:
                    await engine.dispose()
                log.info("mcp stopped")

    routes: list[Route | Mount] = [
        Route(p, resource_metadata, methods=["GET"])
        for p in metadata_paths(settings.mcp_resource_url)
    ]
    routes += [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/readyz", readyz, methods=["GET"]),
        Mount("/", app=gate),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    return app
