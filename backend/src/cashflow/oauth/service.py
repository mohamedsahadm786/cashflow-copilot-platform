"""The authorization server's steps (4.4, ADR-030; OAuth 2.1 draft 13, RFC 7636, RFC 8707,
RFC 9207, RFC 7009, the MCP authorization spec 2026-07-28).

    check_request(params)          GET /oauth/authorize: client, redirect URI, PKCE, resource,
                                   scope → a sealed request for the consent screen (10 min)
    consent(user, sealed, allow)   the person's Allow / Deny (audited) → the redirect back to
                                   the client: `code` (60 s, single use) or `access_denied`
    exchange_code(form)            POST /oauth/token (authorization_code): PKCE, redirect URI,
                                   client, resource → access token (15 min) + refresh token
    refresh(form)                  POST /oauth/token (refresh_token): rotation; a used token
                                   coming back revokes the whole grant (reuse detection)
    revoke(token, client_id)       POST /oauth/revoke (RFC 7009): the grant ends
    revoke_user_grants(...)        the user's web logout (a role change is seen at refresh
                                   and by the MCP server's per-request grant check)
    register(metadata, ip)         6.6c: RFC 7591 Dynamic Client Registration, redirect URIs
                                   on the allowed AI-app hosts only (`mcp_clients`)

6.6c (ADR-043): a client is pre-registered (settings) or registered (DCR, `mcp_clients`);
either may be confidential (a secret's SHA-256), then the token and revoke endpoints require
`client_secret` (post or basic). Every grant records the client's **app**; a company that
switched that app off (Settings -> AI apps, `tenants.mcp_allowed_apps`) gets no consent, no
code exchange and no refresh, and the MCP server refuses its live grants at once.

Errors before the client and its redirect URI are trusted are **never redirected** (an open
redirector otherwise); later ones go back to the client as `?error=…&state=…&iss=…`.
The clock is injected everywhere (expiry tests).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import secrets
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.auth.sso_flow import FlowError, seal, unseal
from cashflow.db.enums import ActorType, AiApp, Role
from cashflow.db.models.access import Tenant, User
from cashflow.db.models.mcp import McpAuthCode, McpGrant, McpRefreshToken
from cashflow.db.models.platform import McpClient
from cashflow.oauth import pkce
from cashflow.oauth import scopes as sc
from cashflow.oauth.clients import (
    APP_NAMES,
    AUTH_METHODS,
    ClientConfigError,
    OAuthClient,
    app_for,
    check_registered_redirect,
    redirect_host,
    secret_hash,
)
from cashflow.oauth.resource import canonical, same_resource
from cashflow.oauth.tokens import ACCESS_TTL, McpTokenIssuer
from cashflow.platform.audit import platform_audit
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

CODE_TTL = dt.timedelta(seconds=60)
REFRESH_TTL = dt.timedelta(days=7)
REQUEST_TTL_S = 10 * 60  # the consent screen (RFC 6749 §4.1.2: 10 minutes at most)
_AAD = b"cashflow mcp consent request v1"
MAX_STATE = 500


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class AuthorizeError(Exception):
    """Refused before the redirect URI is trusted: shown to the person, never redirected."""


class OAuthError(Exception):
    """An RFC 6749 §5.2 error (token endpoint) or a redirected §4.1.2.1 error."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


@dataclass(frozen=True, slots=True)
class ConsentRequest:
    """What the person is asked to allow (unsealed from the consent page's `request`)."""

    client: OAuthClient
    redirect_uri: str  # the one this request named (exactly one of the client's)
    scopes: tuple[str, ...]
    resource: str
    code_challenge: str
    state: str | None


@dataclass(frozen=True, slots=True)
class TokenSet:
    access_token: str
    refresh_token: str
    expires_in: int
    scope: str


class OAuthService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession] | None,
        issuer: McpTokenIssuer,
        clients: Mapping[str, OAuthClient],
        *,
        issuer_url: str,
        resource_url: str,
        flow_key: bytes | None,
        clock: Callable[[], dt.datetime] = utc_now,
        dcr_hosts: tuple[str, ...] = (),
    ) -> None:
        self._sessions, self._issuer, self._clients = sessionmaker, issuer, clients
        self.issuer_url, self.resource_url = issuer_url, resource_url
        self._key, self._clock = flow_key, clock
        self.dcr_hosts = tuple(h.strip().lower() for h in dcr_hosts if h.strip())

    @property
    def registration_open(self) -> bool:
        return self.configured and bool(self.dcr_hosts)

    @property
    def configured(self) -> bool:
        return self._key is not None

    def bind(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        """The database, once the API's lifespan has opened it (the app is built before)."""
        self._sessions = sessionmaker

    @property
    def _sm(self) -> async_sessionmaker[AsyncSession]:
        if self._sessions is None:
            raise RuntimeError("OAuthService is not bound to a database yet")
        return self._sessions

    # ------------------------------------------------------------- clients
    async def find_client(self, client_id: str | None) -> OAuthClient | None:
        """A pre-registered client (settings), else a registered one (`mcp_clients`)."""
        if not client_id:
            return None
        found = self._clients.get(client_id)
        if found is not None or not client_id.startswith("dcr-") or self._sessions is None:
            return found
        async with self._sessions() as s, s.begin():
            row = await s.get(McpClient, client_id)
        if row is None:
            return None
        return OAuthClient(
            row.client_id,
            row.client_name,
            tuple(row.redirect_uris),
            row.app,
            row.client_secret_hash,
            registered=True,
        )

    async def _authenticated(self, form: Mapping[str, str]) -> OAuthClient:
        """The token / revoke endpoints' client: known, and if confidential, with its secret
        (RFC 6749 §2.3.1: client_secret_post; client_secret_basic arrives here merged by the
        route). A public client sending a secret is refused (it has none)."""
        client = await self.find_client(form.get("client_id"))
        if client is None:
            raise OAuthError("invalid_client", "unknown client", 401)
        secret = form.get("client_secret")
        if client.confidential:
            if not client.secret_matches(secret):
                raise OAuthError("invalid_client", "client authentication failed", 401)
        elif secret:
            raise OAuthError("invalid_client", "this client has no secret", 401)
        return client

    # ------------------------------------------------------------- authorize
    async def client(self, client_id: str | None, redirect_uri: str | None) -> OAuthClient:
        """The client and its redirect URI, or AuthorizeError (nothing is redirected)."""
        client = await self.find_client(client_id)
        if client is None:
            raise AuthorizeError("unknown client")
        if not client.accepts(redirect_uri):
            raise AuthorizeError("the redirect URI is not one registered for this client")
        return client

    def error_redirect(self, redirect_uri: str, error: str, state: str | None, desc: str) -> str:
        return self._back(redirect_uri, {"error": error, "error_description": desc}, state)

    def _back(self, redirect_uri: str, params: dict[str, str], state: str | None) -> str:
        # RFC 9207: `iss` on every authorization response, errors included (MCP: SHOULD;
        # ChatGPT uses its stable callback only for servers that send it).
        query = params | ({"state": state} if state is not None else {}) | {"iss": self.issuer_url}
        return f"{redirect_uri}?{urlencode(query)}"

    async def check_request(self, params: Mapping[str, str]) -> tuple[OAuthClient, str]:
        """Validate an authorization request. Returns the client and the sealed request for
        the consent screen. AuthorizeError: show it; OAuthError: redirect it to the client."""
        if self._key is None:
            raise AuthorizeError("MCP authorization is not configured (SSO_FLOW_KEY)")
        client = await self.client(params.get("client_id"), params.get("redirect_uri"))
        state = params.get("state")
        if state is not None and len(state) > MAX_STATE:
            raise OAuthError("invalid_request", "state is too long")
        if params.get("response_type") != "code":
            raise OAuthError("unsupported_response_type", "only response_type=code")
        if params.get("code_challenge_method") != pkce.METHOD:
            raise OAuthError("invalid_request", "PKCE with code_challenge_method=S256 is required")
        if not pkce.valid_challenge(params.get("code_challenge")):
            raise OAuthError("invalid_request", "code_challenge must be 43 base64url characters")
        if not same_resource(params.get("resource"), self.resource_url):
            raise OAuthError("invalid_target", "resource must be this MCP server's URI")
        try:
            scopes = sc.parse(params.get("scope"))
        except sc.ScopeError as exc:
            raise OAuthError("invalid_scope", str(exc)) from None
        body = {
            "c": client.client_id,
            "ru": params["redirect_uri"],
            "sc": list(scopes),
            "res": canonical(self.resource_url),
            "cc": params["code_challenge"],
            "st": state,
        }
        sealed = seal(self._key, body, self._clock().timestamp(), aad=_AAD, ttl_s=REQUEST_TTL_S)
        return client, sealed

    async def open_request(self, sealed: str) -> ConsentRequest:
        """The consent screen's request, or OAuthError (tampered, expired, unknown client)."""
        if self._key is None:
            raise OAuthError("server_error", "not configured", 503)
        try:
            body = unseal(self._key, sealed, self._clock().timestamp(), aad=_AAD)
        except FlowError:
            raise OAuthError(
                "invalid_request", "the authorization request expired; start again"
            ) from None
        client = await self.find_client(str(body.get("c")))
        if client is None or not client.accepts(body.get("ru")):
            raise OAuthError("invalid_request", "unknown client")
        return ConsentRequest(
            client=client,
            redirect_uri=str(body["ru"]),
            scopes=tuple(body["sc"]),
            resource=str(body["res"]),
            code_challenge=str(body["cc"]),
            state=body.get("st"),
        )

    # --------------------------------------------------------------- consent
    async def consent(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, role: Role, sealed: str, allow: bool
    ) -> str:
        """The person's decision → where the browser goes next (the client's redirect URI)."""
        req = await self.open_request(sealed)
        now = self._clock()
        refused = False
        async with tenant_transaction(self._sm, tenant_id) as s:
            details = {
                "client_id": req.client.client_id,
                "client_name": req.client.name,
                "app": req.client.app.value,
                "redirect_host": redirect_host(req.redirect_uri),
                "scopes": sc.render(req.scopes),
                "resource": req.resource,
            }
            if allow and not await app_allowed(s, tenant_id, req.client.app):
                # 6.6c: the company switched this AI app off (Settings -> AI apps).
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.USER,
                    actor_id=user_id,
                    action="mcp.consent_refused",
                    subject_type="user",
                    subject_id=user_id,
                    details=details | {"reason": "app_disabled"},
                )
                refused = True
            elif not allow:
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.USER,
                    actor_id=user_id,
                    action="mcp.consent_denied",
                    subject_type="user",
                    subject_id=user_id,
                    details=details,
                )
                return self.error_redirect(
                    req.redirect_uri, "access_denied", req.state, "the user denied access"
                )
        if refused:
            return self.error_redirect(
                req.redirect_uri,
                "access_denied",
                req.state,
                f"{APP_NAMES[req.client.app]} is switched off for this company",
            )
        async with tenant_transaction(self._sm, tenant_id) as s:
            grant = McpGrant(
                tenant_id=tenant_id,
                user_id=user_id,
                client_id=req.client.client_id,
                scopes=sc.render(req.scopes),
                resource=req.resource,
                role=role,
                app=req.client.app,
            )
            s.add(grant)
            await s.flush()
            code = secrets.token_urlsafe(32)
            s.add(
                McpAuthCode(
                    tenant_id=tenant_id,
                    grant_id=grant.id,
                    code_hash=token_hash(code),
                    redirect_uri=req.redirect_uri,
                    code_challenge=req.code_challenge,
                    expires_at=now + CODE_TTL,
                )
            )
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.USER,
                actor_id=user_id,
                action="mcp.consent_granted",
                subject_type="mcp_grant",
                subject_id=grant.id,
                details=details | {"role": role.value},
            )
        return self._back(req.redirect_uri, {"code": code}, req.state)

    # ----------------------------------------------------------------- token
    async def exchange_code(self, form: Mapping[str, str]) -> TokenSet:
        code, client_id = form.get("code"), form.get("client_id")
        if not code or not client_id:
            raise OAuthError("invalid_request", "code and client_id are required")
        await self._authenticated(form)
        if "resource" in form and not same_resource(form["resource"], self.resource_url):
            raise OAuthError("invalid_target", "resource must be this MCP server's URI")
        found = await self._find(
            "SELECT code_id AS id, tenant_id FROM mcp_find_auth_code(:h)", token_hash(code)
        )
        if found is None:
            raise OAuthError("invalid_grant", "unknown or expired code")
        row_id, tenant_id = found
        now = self._clock()
        replay = app_off = False
        async with tenant_transaction(self._sm, tenant_id) as s:
            row = (
                await s.execute(
                    select(McpAuthCode).where(McpAuthCode.id == row_id).with_for_update()
                )
            ).scalar_one()
            grant = await self._grant(s, row.grant_id)
            if row.used_at is not None:
                # OAuth 2.1 §4.1.3: a code used twice → revoke what it issued.
                await self._revoke_in(s, grant, "code_replay", now)
                replay = True
            elif row.expires_at <= now or grant.revoked_at is not None:
                raise OAuthError("invalid_grant", "unknown or expired code")
            elif grant.client_id != client_id or form.get("redirect_uri") != row.redirect_uri:
                raise OAuthError("invalid_grant", "the code was issued to another client or URI")
            elif not pkce.verify(form.get("code_verifier"), row.code_challenge):
                raise OAuthError("invalid_grant", "PKCE verification failed")
            elif not await app_allowed(s, tenant_id, grant.app):
                await self._revoke_in(s, grant, "app_disabled", now)
                app_off = True  # nothing issued; the grant is gone
            else:
                row.used_at = now
                user = await self._live_user(s, grant, now)
                tokens = await self._issue(s, grant, user.role, now)
                await audit.append(
                    s,
                    tenant_id=tenant_id,
                    actor_type=ActorType.USER,
                    actor_id=grant.user_id,
                    action="mcp.authorized",
                    subject_type="mcp_grant",
                    subject_id=grant.id,
                    details={"client_id": grant.client_id, "scopes": grant.scopes},
                )
        if replay:
            log.warning("mcp authorization code replayed: grant revoked")
            raise OAuthError("invalid_grant", "unknown or expired code")
        if app_off:
            raise OAuthError("invalid_grant", "this AI app is switched off for the company")
        return tokens

    async def refresh(self, form: Mapping[str, str]) -> TokenSet:
        token, client_id = form.get("refresh_token"), form.get("client_id")
        if not token or not client_id:
            raise OAuthError("invalid_request", "refresh_token and client_id are required")
        await self._authenticated(form)
        if "resource" in form and not same_resource(form["resource"], self.resource_url):
            raise OAuthError("invalid_target", "resource must be this MCP server's URI")
        found = await self._find(
            "SELECT token_id AS id, tenant_id FROM mcp_find_refresh_token(:h)", token_hash(token)
        )
        if found is None:
            raise OAuthError("invalid_grant", "unknown or expired refresh token")
        row_id, tenant_id = found
        now = self._clock()
        failure: str | None = None
        async with tenant_transaction(self._sm, tenant_id) as s:
            old = (
                await s.execute(
                    select(McpRefreshToken).where(McpRefreshToken.id == row_id).with_for_update()
                )
            ).scalar_one()
            grant = await self._grant(s, old.grant_id)
            user = await s.get(User, grant.user_id)
            asked = form.get("scope")
            if grant.revoked_at is not None or old.expires_at <= now:
                failure = "unknown or expired refresh token"
            elif old.replaced_by is not None or old.used_at is not None:
                await self._revoke_in(s, grant, "reuse", now)
                failure = "unknown or expired refresh token"
            elif grant.client_id != client_id:
                failure = "the refresh token was issued to another client"
            elif user is None or not user.is_active or user.locked_at is not None:
                await self._revoke_in(s, grant, "user_disabled", now)
                failure = "the user can no longer sign in"
            elif user.role is not grant.role:
                # A role change ends the grant: the person must consent again as who they are now.
                await self._revoke_in(s, grant, "role_changed", now)
                failure = "the user's role changed; authorize again"
            elif not await app_allowed(s, tenant_id, grant.app):
                await self._revoke_in(s, grant, "app_disabled", now)
                failure = "this AI app is switched off for the company"
            elif asked is not None and not set(asked.split()) <= set(grant.scopes.split()):
                failure = "a refresh can't widen the scopes"
            else:
                tokens = await self._issue(s, grant, user.role, now, replacing=old)
        if failure is not None:
            raise OAuthError("invalid_grant", failure)
        return tokens

    async def revoke(
        self, token: str | None, client_id: str | None, client_secret: str | None = None
    ) -> None:
        """RFC 7009: always "OK" to the caller (an unknown token is not an error)."""
        if not token:
            return
        found = await self._find(
            "SELECT token_id AS id, tenant_id FROM mcp_find_refresh_token(:h)", token_hash(token)
        )
        if found is None:
            return
        client = await self.find_client(client_id)
        if client is None or (client.confidential and not client.secret_matches(client_secret)):
            return  # RFC 7009 §2.1: the client must authenticate; still "200 OK" to the caller
        row_id, tenant_id = found
        async with tenant_transaction(self._sm, tenant_id) as s:
            row = await s.get(McpRefreshToken, row_id)
            if row is None:
                return
            grant = await self._grant(s, row.grant_id)
            if grant.client_id == client_id and grant.revoked_at is None:
                await self._revoke_in(s, grant, "client_revoked", self._clock())

    # ---------------------------------------------------------- registration
    async def register(self, metadata: Mapping[str, object], ip_key: str) -> dict[str, object]:
        """RFC 7591 §3.1. Raises OAuthError(invalid_redirect_uri / invalid_client_metadata).
        Only https redirect URIs on the allowed AI-app hosts; grant types authorization_code
        (+ refresh_token), response type code; `none` (public, PKCE) unless the client asks
        for client_secret_post / _basic, then a secret is made, shown once, stored hashed."""
        uris = metadata.get("redirect_uris")
        if not isinstance(uris, list) or not 1 <= len(uris) <= 5:
            raise OAuthError("invalid_redirect_uri", "give 1 to 5 redirect_uris")
        try:
            checked = tuple(
                check_registered_redirect(str(u), self.dcr_hosts)
                for u in uris
                if isinstance(u, str)
            )
        except ClientConfigError as exc:
            raise OAuthError("invalid_redirect_uri", str(exc)) from None
        if len(checked) != len(uris):
            raise OAuthError("invalid_redirect_uri", "redirect_uris must be strings")
        method = metadata.get("token_endpoint_auth_method", "none")
        if method not in AUTH_METHODS:
            raise OAuthError(
                "invalid_client_metadata", f"token_endpoint_auth_method: {AUTH_METHODS}"
            )
        grants = metadata.get("grant_types", ["authorization_code"])
        if not isinstance(grants, list) or not set(grants) <= {
            "authorization_code",
            "refresh_token",
        }:
            raise OAuthError(
                "invalid_client_metadata", "grant_types: authorization_code, refresh_token"
            )
        responses = metadata.get("response_types", ["code"])
        if responses != ["code"]:
            raise OAuthError("invalid_client_metadata", "response_types: code")
        raw_name = metadata.get("client_name")
        name = " ".join(str(raw_name).split())[:100] if isinstance(raw_name, str) else ""
        app = app_for("", checked)
        name = name or APP_NAMES[app]
        client_id = "dcr-" + secrets.token_urlsafe(24)
        secret = None if method == "none" else secrets.token_urlsafe(32)
        issued_at = int(self._clock().timestamp())
        async with self._sm() as s, s.begin():
            s.add(
                McpClient(
                    client_id=client_id,
                    client_name=name,
                    redirect_uris=list(checked),
                    app=app,
                    token_endpoint_auth_method=str(method),
                    client_secret_hash=None if secret is None else secret_hash(secret),
                )
            )
            await s.flush()
            await platform_audit(
                s,
                actor_id=None,
                action="mcp.client_registered",
                subject_type="mcp_client",
                subject_id=client_id,
                details={
                    "app": app.value,
                    "client_name": name,
                    "redirect_hosts": sorted({redirect_host(u) for u in checked}),
                    "auth_method": method,
                    "ip": ip_key,
                },
            )
        log.info("mcp client registered", extra={"app": app.value})
        answer: dict[str, object] = {
            "client_id": client_id,
            "client_id_issued_at": issued_at,
            "client_name": name,
            "redirect_uris": list(checked),
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": method,
        }
        if secret is not None:
            answer |= {"client_secret": secret, "client_secret_expires_at": 0}
        return answer

    # --------------------------------------------------------------- helpers
    async def _find(self, sql: str, digest: str) -> tuple[uuid.UUID, uuid.UUID] | None:
        async with self._sm() as session, session.begin():
            row = (await session.execute(text(sql), {"h": digest})).one_or_none()
        return None if row is None else (row.id, row.tenant_id)

    @staticmethod
    async def _grant(s: AsyncSession, grant_id: uuid.UUID) -> McpGrant:
        return (
            await s.execute(select(McpGrant).where(McpGrant.id == grant_id).with_for_update())
        ).scalar_one()

    async def _live_user(self, s: AsyncSession, grant: McpGrant, now: dt.datetime) -> User:
        user = await s.get(User, grant.user_id)
        if user is None or not user.is_active or user.locked_at is not None:
            raise OAuthError("invalid_grant", "the user can no longer sign in")
        if user.role is not grant.role:
            raise OAuthError("invalid_grant", "the user's role changed; authorize again")
        return user

    async def _issue(
        self,
        s: AsyncSession,
        grant: McpGrant,
        role: Role,
        now: dt.datetime,
        replacing: McpRefreshToken | None = None,
    ) -> TokenSet:
        refresh_token = secrets.token_urlsafe(32)
        new = McpRefreshToken(
            tenant_id=grant.tenant_id,
            grant_id=grant.id,
            token_hash=token_hash(refresh_token),
            expires_at=now + REFRESH_TTL,
        )
        s.add(new)
        await s.flush()
        if replacing is not None:
            replacing.used_at, replacing.replaced_by = now, new.id
        scopes = tuple(grant.scopes.split())
        access = self._issuer.issue(
            user_id=grant.user_id,
            tenant_id=grant.tenant_id,
            role=role,
            client_id=grant.client_id,
            scopes=scopes,
            grant_id=grant.id,
            now=now,
        )
        return TokenSet(access, refresh_token, int(ACCESS_TTL.total_seconds()), grant.scopes)

    @staticmethod
    async def _revoke_in(s: AsyncSession, grant: McpGrant, reason: str, now: dt.datetime) -> None:
        await revoke_grant(s, grant, reason, now)


async def revoke_grant(s: AsyncSession, grant: McpGrant, reason: str, now: dt.datetime) -> None:
    """End a grant (its refresh tokens die with it; the MCP server refuses its access tokens
    from the next request). Audited `mcp.grant_revoked {client_id, reason}`."""
    if grant.revoked_at is not None:
        return
    await s.execute(
        update(McpGrant)
        .where(McpGrant.id == grant.id)
        .values(revoked_at=now, revoked_reason=reason)
    )
    grant.revoked_at, grant.revoked_reason = now, reason
    await audit.append(
        s,
        tenant_id=grant.tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action="mcp.grant_revoked",
        subject_type="mcp_grant",
        subject_id=grant.id,
        details={"client_id": grant.client_id, "reason": reason},
    )


async def app_allowed(s: AsyncSession, tenant_id: uuid.UUID, app: AiApp) -> bool:
    """The company's switch (Settings -> AI apps), read in its own transaction."""
    allowed = await s.scalar(select(Tenant.mcp_allowed_apps).where(Tenant.id == tenant_id))
    return allowed is not None and app.value in allowed


async def revoke_app_grants(s: AsyncSession, apps: set[AiApp], now: dt.datetime) -> int:
    """6.6c: the company switched these apps off: every live grant of them ends at once."""
    if not apps:
        return 0
    grants = (
        await s.scalars(
            select(McpGrant)
            .where(McpGrant.app.in_(apps), McpGrant.revoked_at.is_(None))
            .with_for_update()
        )
    ).all()
    for grant in grants:
        await revoke_grant(s, grant, "app_disabled", now)
    return len(grants)


async def revoke_user_grants(
    s: AsyncSession, user_id: uuid.UUID, reason: str, now: dt.datetime
) -> int:
    """Every live grant of a user, inside the caller's tenant transaction (the web logout:
    "revocation on logout", ADR-030). Returns how many."""
    grants = (
        await s.scalars(
            select(McpGrant)
            .where(McpGrant.user_id == user_id, McpGrant.revoked_at.is_(None))
            .with_for_update()
        )
    ).all()
    for grant in grants:
        await revoke_grant(s, grant, reason, now)
    return len(grants)


async def grant_is_live(
    sessionmaker: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    grant_id: uuid.UUID,
    user_id: uuid.UUID,
    role: Role,
) -> bool:
    """The MCP server's per-request check: the grant still stands, the user is still active,
    unlocked and has the role the token says (a revocation or role change acts at once)."""
    async with tenant_transaction(sessionmaker, tenant_id) as s:
        row = (
            await s.execute(
                select(
                    McpGrant.revoked_at,
                    User.is_active,
                    User.locked_at,
                    User.role,
                    Tenant.status,
                    McpGrant.app,
                    Tenant.mcp_allowed_apps,
                )
                .join(User, User.id == McpGrant.user_id)
                .join(Tenant, Tenant.id == McpGrant.tenant_id)
                .where(McpGrant.id == grant_id, McpGrant.user_id == user_id)
            )
        ).one_or_none()
    if row is None:
        return False
    revoked_at, is_active, locked_at, current_role, tenant_status, app, allowed = row
    return (
        app.value in (allowed or [])
        and revoked_at is None
        and is_active
        and locked_at is None
        and current_role is role
        and str(getattr(tenant_status, "value", tenant_status)) == "active"
    )
