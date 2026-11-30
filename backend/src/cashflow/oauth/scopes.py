"""The MCP scopes and what they need from the user's role (4.4, ADR-030).

    effective rights = the token's scopes ∩ the role's permissions ∩ the token's tenant (RLS)

A scope is what the **person allowed the client** to do on their behalf at the consent
screen; the permission is what the **person themselves** may do (BLUEPRINT 12.4). Both must
hold for every tool call. The tenant comes from the token only, never a tool argument.

| Scope         | Tools                                  | Role permission needed |
|---------------|----------------------------------------|------------------------|
| `mcp:read`    | aging, customer, invoice, dispute, cases | READ_DATA (every role) |
| `mcp:propose` | propose_reminder (a person still approves in the app) | APPROVE (analyst and up) |
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from cashflow.auth.permissions import Permission, has_permission
from cashflow.db.enums import Role

READ = "mcp:read"
PROPOSE = "mcp:propose"


@dataclass(frozen=True, slots=True)
class ScopeInfo:
    name: str
    description: str  # shown on the consent screen
    permission: Permission


SCOPES: dict[str, ScopeInfo] = {
    READ: ScopeInfo(
        READ,
        "Read your receivables: aging, customers, invoices, disputes and collection cases",
        Permission.READ_DATA,
    ),
    PROPOSE: ScopeInfo(
        PROPOSE,
        "Ask for a reminder draft. Nothing is sent: a person approves it in Cashflow Copilot",
        Permission.APPROVE,
    ),
}
SUPPORTED = tuple(SCOPES)  # the order is the metadata's `scopes_supported`
DEFAULT = (READ,)  # an authorization request without `scope`


class ScopeError(ValueError):
    """An unknown scope (OAuth `invalid_scope`)."""


def parse(value: str | None) -> tuple[str, ...]:
    """A space-separated `scope` parameter → the known scopes in our order (None → default).
    An unknown scope is an error, never silently dropped (the client must know)."""
    if value is None or not value.strip():
        return DEFAULT
    asked = set(value.split())
    unknown = asked - set(SCOPES)
    if unknown:
        raise ScopeError(f"unknown scope: {' '.join(sorted(unknown))}")
    return tuple(s for s in SUPPORTED if s in asked)


def render(scopes: Iterable[str]) -> str:
    return " ".join(scopes)


def role_allows(role: Role, scope: str) -> bool:
    """May this role use this scope at all (the consent screen says so for each scope)."""
    return has_permission(role, SCOPES[scope].permission)


def allowed(scopes: Iterable[str], role: Role, needed: str) -> bool:
    """The rule of every tool call: the scope was granted **and** the role permits it."""
    return needed in set(scopes) and role_allows(role, needed)
