"""Who may do what: the permission matrix of docs/BLUEPRINT.md section 12.4, as data.

Routes ask for a *permission*, never a role (`require(Permission.UPLOAD_AND_MATCH)`, not
"analyst or controller"), so changing who may do something is a one-line change here.
This is checked in the API on every request; hiding a button in the UI is never the security.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

from cashflow.db.enums import Role


class Permission(StrEnum):
    READ_DATA = "read_data"  # invoices, queues, dashboards
    # May use the approve endpoints at all. Whether the amount is allowed is a second check
    # against the tenant's `approval_limits` rows (section 7, phase 1.4b). A tenant_admin
    # has this permission but no limit rows by default, so it can't approve anything until
    # the tenant deliberately gives its admin a limit (matrix: "unless given a limit").
    APPROVE = "approve"
    UPLOAD_AND_MATCH = "upload_and_match"  # upload a bank file, manual match
    READ_LIMITS = "read_limits"
    MANAGE_TENANT = "manage_tenant"  # users, connections, limits
    READ_AUDIT = "read_audit"
    # Release a sales hold (4.0, ADR-021): dunning may go on although a large deal is open.
    # Controllers and tenant admins, the roles that own collections; not analysts.
    RELEASE_SALES_HOLD = "release_sales_hold"
    # Upload, replace and delete contracts and policies (P2-11, ADR-044): what the dispute
    # agent cites. Controllers (who own disputes) and tenant admins; every role may view them.
    MANAGE_DOCUMENTS = "manage_documents"


ROLE_PERMISSIONS: Mapping[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset({Permission.READ_DATA}),
    Role.ANALYST: frozenset(
        {Permission.READ_DATA, Permission.APPROVE, Permission.UPLOAD_AND_MATCH}
    ),
    Role.CONTROLLER: frozenset(
        {
            Permission.READ_DATA,
            Permission.APPROVE,
            Permission.UPLOAD_AND_MATCH,
            Permission.READ_LIMITS,
            Permission.READ_AUDIT,
            Permission.RELEASE_SALES_HOLD,
            Permission.MANAGE_DOCUMENTS,
        }
    ),
    Role.TENANT_ADMIN: frozenset(
        {
            Permission.READ_DATA,
            Permission.APPROVE,
            Permission.READ_LIMITS,
            Permission.MANAGE_TENANT,
            Permission.READ_AUDIT,
            Permission.RELEASE_SALES_HOLD,
            Permission.MANAGE_DOCUMENTS,
        }
    ),
}


def has_permission(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
