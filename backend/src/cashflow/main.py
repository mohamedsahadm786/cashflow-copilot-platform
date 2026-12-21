"""The API process: an app factory, so tests can build an app with their own settings.

Run it (repo root, `make up` first):
    make api
which is `uvicorn --factory cashflow.main:create_app --port 8000 --no-access-log`.

A factory instead of a module-level `app = FastAPI()`: importing this module has no side
effects, and nothing reads the environment until the app is really built.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

import httpx2
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from cashflow import __version__
from cashflow.api import (
    approvals,
    audit,
    auth,
    bank_accounts,
    cash,
    collections,
    connections,
    dashboard,
    disputes,
    documents,
    einvoice_webhook,
    health,
    inbox,
    invites,
    mailbox,
    oauth,
    onboarding,
    password_reset,
    platform,
    platform_mailbox,
    sales_holds,
    sso,
    users,
    webhooks,
)
from cashflow.api.health import ReadinessCheck
from cashflow.api.middleware import RequestContextMiddleware
from cashflow.api.problems import install_problem_handlers
from cashflow.api.settings import router as settings_router
from cashflow.auth.keys import load_signing_key
from cashflow.auth.login_limits import LoginLimiter
from cashflow.auth.oidc import OidcClient
from cashflow.auth.reset import PasswordResetService
from cashflow.auth.service import AuthService
from cashflow.auth.sso_flow import load_key
from cashflow.auth.tokens import TokenIssuer
from cashflow.config import AppEnv, Settings, load_settings, mcp_https_problem
from cashflow.mail.push import PushVerifier
from cashflow.oauth.clients import parse_clients
from cashflow.oauth.service import OAuthService
from cashflow.oauth.tokens import McpTokenIssuer
from cashflow.observability import tracing
from cashflow.observability.logs import configure_logging
from cashflow.onboarding.mailer import mailer_from_settings
from cashflow.platform.mfa import PlatformMfaService
from cashflow.platform.service import PlatformAuthService
from cashflow.ratelimit import RateLimiter, Rules
from cashflow.security.envelope import Kms, kms_from_settings

log = logging.getLogger(__name__)


def default_readiness_checks(engine: AsyncEngine, redis: Redis) -> dict[str, ReadinessCheck]:
    async def postgres() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def redis_ping() -> None:
        await redis.ping()

    return {"postgres": postgres, "redis": redis_ping}


def create_app(
    settings: Settings | None = None,
    readiness_checks: Mapping[str, ReadinessCheck] | None = None,
) -> FastAPI:
    """Build the API. Tests pass `settings` and fake `readiness_checks`."""
    settings = settings or load_settings()
    configure_logging(settings.log_level, settings.service_name)
    tracing.configure_tracing(settings, "api")  # off unless OTEL_EXPORTER_OTLP_ENDPOINT is set
    # Loaded now, not at the first login: missing or wrong keys stop the process at start.
    signing_key = load_signing_key(settings.jwt_private_key_path, settings.jwt_public_key_path)
    token_issuer = TokenIssuer(signing_key, issuer=settings.jwt_issuer)
    # 4.4 (ADR-030): the authorization server for MCP clients. Its tokens are signed with the
    # same key but carry the MCP server as their audience, never `cashflow-api`.
    mcp_issuer = McpTokenIssuer(
        signing_key, issuer=settings.mcp_auth_issuer, resource_url=settings.mcp_resource_url
    )
    # A bad entry stops the start. 6.6c: + the confidential clients' secret hashes.
    oauth_clients = parse_clients(settings.mcp_oauth_clients, settings.mcp_client_secret_hashes)
    flow_key = load_key(settings.sso_flow_key.get_secret_value()) if settings.sso_flow_key else None
    if (problem := mcp_https_problem(settings)) is not None:
        log.warning("MCP authorization is off", extra={"reason": problem})
        flow_key = None  # the authorization endpoints answer 404

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Clients are created here, not at import time, and closed on shutdown.
        engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_size=settings.api_db_pool_size,
            max_overflow=settings.api_db_max_overflow,
            pool_pre_ping=True,
            connect_args={"timeout": 5},
        )
        redis = Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2
        )
        tracing.instrument_engine(engine)
        app.state.engine, app.state.redis = engine, redis
        # Every tenant query goes through cashflow.tenancy.context.tenant_transaction(...).
        app.state.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
        app.state.rate_limiter = RateLimiter(redis)
        app.state.auth_service = AuthService(
            app.state.sessionmaker,
            token_issuer,
            LoginLimiter(redis),
            rate_limiter=app.state.rate_limiter,
            refresh_rule=app.state.rate_rules.refresh,
            reuse_grace=dt.timedelta(seconds=settings.refresh_reuse_grace_seconds),
        )
        app.state.oauth.bind(app.state.sessionmaker)
        # 6.6c: our staff's login (the platform console), the same limiter as tenant users.
        bootstrap = settings.platform_bootstrap_token
        app.state.platform_auth = PlatformAuthService(
            app.state.sessionmaker,
            token_issuer,
            LoginLimiter(redis),
            bootstrap.get_secret_value() if bootstrap is not None else None,
        )

        # P3-22a: staff MFA. The KMS is read at each use (tests put a LocalKms on app.state).
        def staff_kms() -> Kms:
            found: Kms | None = getattr(app.state, "kms", None)
            return found or kms_from_settings(settings)

        app.state.platform_mfa = PlatformMfaService(
            app.state.sessionmaker, app.state.platform_auth, staff_kms
        )
        # 6.6d: the gmail mailer reads the platform mailbox from the database.
        bind = getattr(app.state.platform_mailer, "bind", None)
        if bind is not None:
            bind(app.state.sessionmaker)
        # 6.6d: password reset by e-mail (the mailer is read at each send: tests swap it).
        app.state.password_resets = PasswordResetService(
            app.state.sessionmaker,
            lambda: app.state.platform_mailer,
            app.state.rate_limiter,
            app.state.rate_rules.reset_account,
            LoginLimiter(redis),
            public_url=settings.public_web_url,
            ttl=dt.timedelta(minutes=settings.password_reset_ttl_minutes),
        )
        # SSO (2.7): one HTTP client for discovery, signing keys and the code exchange.
        app.state.oidc = OidcClient(httpx2.AsyncClient(follow_redirects=False))
        # Gmail push (3.1a): Google's keys, fetched and cached by the verifier. Off (None)
        # unless both push settings are set; the webhook then answers 404.
        app.state.push_verifier = None
        if settings.gmail_push_audience and settings.gmail_push_service_account:
            app.state.push_verifier = PushVerifier(
                httpx2.AsyncClient(follow_redirects=False),
                audience=settings.gmail_push_audience,
                service_account=settings.gmail_push_service_account,
            )
        app.state.readiness_checks = readiness_checks or default_readiness_checks(engine, redis)
        log.info("api started", extra={"version": __version__, "env": settings.app_env.value})
        try:
            yield
        finally:
            await app.state.oidc.aclose()
            if app.state.push_verifier is not None:
                await app.state.push_verifier.aclose()
            await redis.aclose()
            await engine.dispose()
            log.info("api stopped")

    app = FastAPI(
        title="Cashflow Copilot API",
        version=__version__,
        lifespan=lifespan,
        # The interactive docs are a dev convenience; prod serves only the OpenAPI JSON.
        docs_url=None if settings.app_env is AppEnv.PROD else "/docs",
        redoc_url=None,
    )
    tracing.instrument_app(app)
    app.state.settings = settings
    app.state.token_issuer = token_issuer
    app.state.oauth = OAuthService(
        None,  # bound to the database in the lifespan
        mcp_issuer,
        oauth_clients,
        issuer_url=settings.mcp_auth_issuer,
        resource_url=settings.mcp_resource_url,
        flow_key=flow_key,
        dcr_hosts=tuple(settings.mcp_dcr_allowed_redirect_hosts),
    )
    app.state.rate_rules = Rules.from_settings(settings)
    # 6.6c invitations, 6.6d password resets: how platform e-mails leave (PLATFORM_MAILER).
    app.state.platform_mailer = mailer_from_settings(settings)
    install_problem_handlers(app)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(auth.wellknown)
    app.include_router(sso.router)
    app.include_router(approvals.router)
    app.include_router(audit.router)
    app.include_router(cash.router)
    app.include_router(bank_accounts.router)
    app.include_router(settings_router)
    app.include_router(disputes.router)
    app.include_router(inbox.router)  # 3.9: the "needs a person" inbox, the original email
    app.include_router(sales_holds.router)  # 4.0: CRM sales holds
    app.include_router(collections.router)  # 4.1: collection cases
    app.include_router(dashboard.router)  # 4.6: the AR dashboard
    app.include_router(documents.router)  # P2-11: contracts and policies uploaded in the app
    app.include_router(webhooks.router)
    app.include_router(mailbox.router)  # 6.6: connect Gmail from the app (web OAuth flow)
    app.include_router(einvoice_webhook.router)  # 4.3: the ASP's MLS status
    # 4.4: the OAuth authorization server for MCP clients (ADR-030).
    app.include_router(oauth.router)
    app.include_router(oauth.consent_router)
    app.include_router(oauth.wellknown)
    # 6.6c: onboarding (ADR-043): the platform console, invitations, users, connections.
    app.include_router(platform.public)
    app.include_router(platform.router)
    app.include_router(invites.router)
    app.include_router(users.router)
    app.include_router(connections.router)
    app.include_router(onboarding.router)
    # 6.6d: password reset by e-mail, and the platform's own sending mailbox.
    app.include_router(password_reset.router)
    app.include_router(password_reset.platform_router)
    app.include_router(platform_mailbox.router)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
        )
    # Added last = outermost: it wraps CORS and the routes, so every response and every
    # log line (even a CORS rejection or a crash) carries the trace_id and request ID.
    app.add_middleware(RequestContextMiddleware)
    return app
