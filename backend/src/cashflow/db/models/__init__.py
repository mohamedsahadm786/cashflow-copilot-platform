"""Importing this package registers every model on `Base.metadata` (Alembic reads it).

When you add a model module, import it here.
"""

from cashflow.db.models import (
    access,
    actions,
    ai,
    cash,
    collections,
    crm,
    customers,
    documents,
    einvoice,
    integrations,
    ledger,
    mail,
    mcp,
    platform,
    search,
)

__all__ = [
    "access",
    "actions",
    "ai",
    "cash",
    "collections",
    "crm",
    "customers",
    "documents",
    "einvoice",
    "integrations",
    "ledger",
    "mail",
    "mcp",
    "platform",
    "search",
]
