"""Odoo 19 via the JSON-2 API (ADR-023)."""

from cashflow.connectors.odoo.client import OdooClient
from cashflow.connectors.odoo.connector import OdooConnector

__all__ = ["OdooClient", "OdooConnector"]
