"""Allowed values for status and kind columns (docs/BLUEPRINT.md sections 5 and 6).

Each one becomes a CHECK constraint through `db_enum()`. Add new enums here as tables need them.
"""

from __future__ import annotations

from enum import StrEnum


class TenantStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    READ_ONLY = "read_only"


class ResidencyTier(StrEnum):
    GLOBAL = "global"
    UAE_MANAGED = "uae_managed"
    UAE_SELFHOSTED = "uae_selfhosted"


class Language(StrEnum):
    EN = "en"
    AR = "ar"


class Role(StrEnum):
    """Tenant roles (platform staff roles live in `platform_users`, phase 1.4+)."""

    TENANT_ADMIN = "tenant_admin"
    CONTROLLER = "controller"
    ANALYST = "analyst"
    VIEWER = "viewer"
