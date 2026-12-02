"""Who is calling the MCP server, for the length of one HTTP request (4.4).

The gate (`cashflow.mcp.gate`) verifies the access token and sets `current`; the tools read
it. The tenant, the user and the role come from the **token only**: a tool argument can
never name another tenant (there is no such argument).
"""

from __future__ import annotations

import contextvars
import uuid
from dataclasses import dataclass

from cashflow.db.enums import Role


@dataclass(frozen=True, slots=True)
class McpPrincipal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role
    client_id: str
    scopes: frozenset[str]
    grant_id: uuid.UUID


current: contextvars.ContextVar[McpPrincipal | None] = contextvars.ContextVar(
    "mcp_principal", default=None
)


class NoPrincipalError(RuntimeError):
    """A tool ran outside the gate (a bug, never a client's doing)."""


def principal() -> McpPrincipal:
    p = current.get()
    if p is None:
        raise NoPrincipalError("no authenticated MCP principal")
    return p
