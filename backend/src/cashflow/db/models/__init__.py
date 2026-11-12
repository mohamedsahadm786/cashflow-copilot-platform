"""Importing this package registers every model on `Base.metadata` (Alembic reads it).

When you add a model module, import it here.
"""

from cashflow.db.models import access, cash, customers, ledger

__all__ = ["access", "cash", "customers", "ledger"]
