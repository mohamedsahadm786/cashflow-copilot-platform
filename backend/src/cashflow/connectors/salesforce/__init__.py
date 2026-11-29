"""The Salesforce CRM connector (phase 4.0, ADR-021): read-only, behind `CrmConnector`."""

from cashflow.connectors.salesforce.client import API_VERSION, SalesforceClient
from cashflow.connectors.salesforce.connector import SalesforceConnector

__all__ = ["API_VERSION", "SalesforceClient", "SalesforceConnector"]
