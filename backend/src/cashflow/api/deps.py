"""Request dependencies: who is calling, may they do this, and their tenant's DB session.

    @router.post("/bank-statements")
    async def upload(
        principal: Annotated[Principal, Depends(require(Permission.UPLOAD_AND_MATCH))],
        session: TenantSession,
    ): ...

The tenant always comes from the verified token (`tid` claim), never from the URL, the
body or a header, so a user of tenant A can't reach tenant B by editing a request.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission, has_permission
from cashflow.auth.tokens import InvalidTokenError, TokenIssuer
from cashflow.db.enums import Role
from cashflow.observability import context as log_context
from cashflow.tenancy.context import tenant_transaction

# auto_error=False: a missing header gets our problem+json 401, not FastAPI's default.
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role


def _unauthenticated(error: str | None = None) -> ProblemError:
    # RFC 6750: tell the client it needs a Bearer token, and why the one it sent failed.
    challenge = "Bearer" if error is None else f'Bearer error="{error}"'
    return ProblemError(
        "unauthenticated",
        "Authentication required",
        401,
        headers={"WWW-Authenticate": challenge},
    )


async def current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AsyncIterator[Principal]:
    if credentials is None:
        raise _unauthenticated()
    issuer: TokenIssuer = request.app.state.token_issuer
    try:
        claims = issuer.verify_access_token(credentials.credentials)
    except InvalidTokenError:
        raise _unauthenticated("invalid_token") from None
    principal = Principal(user_id=claims.user_id, tenant_id=claims.tenant_id, role=claims.role)
    # Every log line of this request now names the tenant and the user.
    with log_context.bound(tenant_id=str(principal.tenant_id), user_id=str(principal.user_id)):
        yield principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


def require(permission: Permission) -> Callable[[Principal], Awaitable[Principal]]:
    """A dependency that lets the request through only if the caller's role has `permission`."""

    async def check(principal: CurrentPrincipal) -> Principal:
        if not has_permission(principal.role, permission):
            raise ProblemError(
                "forbidden",
                "Not allowed",
                403,
                detail=f"Your role ({principal.role.value}) can't do this ({permission.value}).",
            )
        return principal

    return check


async def tenant_session(
    request: Request, principal: CurrentPrincipal
) -> AsyncIterator[AsyncSession]:
    """One tenant-scoped transaction per request (row-level security set from the token)."""
    async with tenant_transaction(request.app.state.sessionmaker, principal.tenant_id) as s:
        yield s


# scope="function": the transaction commits *before* the response is sent, so a client never
# sees "200 OK" for a write whose commit then failed.
TenantSession = Annotated[AsyncSession, Depends(tenant_session, scope="function")]
