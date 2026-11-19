"""What every ERP connector promises (docs/BLUEPRINT.md section 15).

Rules for every connector:
- It returns **our** DTOs below. No Odoo (or SAP, or Dynamics) field names leak past
  `cashflow/connectors/`, so the rest of the app never changes when a new ERP is added.
- It raises only two errors: `TransientConnectorError` (worth retrying: timeouts, 5xx, 429)
  or `PermanentConnectorError` (retrying won't help: bad key, no access, bad request).
- Reads are incremental: `fetch_*(since)` returns what changed at or after `since`, oldest
  first, so the caller can save the newest `updated_at` as its cursor. Seeing a record twice
  is fine (the sync upserts); missing one is not, which is why it is "at or after".
- Writes take a `ref` (our event id): calling twice with the same ref must not pay twice.

Money is `Decimal` with 2 places; times are UTC.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from cashflow.db.enums import InvoiceStatus, Language


class ConnectorError(Exception):
    """Base class. Messages never contain secrets or customer data."""


class TransientConnectorError(ConnectorError):
    """Try again later: timeout, connection refused, 5xx, 429."""


class PermanentConnectorError(ConnectorError):
    """Retrying won't help: 400/401/403/404/422. The connection is set to `error` and the
    tenant_admin gets a task."""


@dataclass(frozen=True, slots=True)
class ConnectionCheck:
    ok: bool
    detail: str  # e.g. "Odoo 19.0, user cashflow-integration"


@dataclass(frozen=True, slots=True)
class ContactDTO:
    erp_id: str
    name: str
    email: str | None
    title: str | None
    phone: str | None


@dataclass(frozen=True, slots=True)
class CustomerDTO:
    erp_id: str
    name: str
    trn: str | None  # UAE tax registration number (15 digits) when the ERP has one
    parent_erp_id: str | None  # the group's parent company
    payment_terms_days: int
    preferred_language: Language
    updated_at: dt.datetime
    contacts: tuple[ContactDTO, ...] = ()


@dataclass(frozen=True, slots=True)
class InvoiceLineDTO:
    line_no: int
    description: str
    quantity: Decimal
    unit_price: Decimal
    vat_rate: Decimal  # 0.0500 = 5 %
    line_total: Decimal  # including VAT


@dataclass(frozen=True, slots=True)
class InvoiceDTO:
    erp_id: str
    number: str  # what the customer sees, e.g. INV-2026-0042
    customer_erp_id: str
    issue_date: dt.date
    due_date: dt.date
    currency: str
    total_amount: Decimal
    open_amount: Decimal
    status: InvoiceStatus
    updated_at: dt.datetime
    lines: tuple[InvoiceLineDTO, ...] = field(default=())


@dataclass(frozen=True, slots=True)
class PaymentDTO:
    """Money received for one invoice (a split payment is one PaymentDTO per invoice)."""

    invoice_erp_id: str
    amount: Decimal
    paid_on: dt.date
    memo: str  # shown in the ERP, e.g. the bank reference


@dataclass(frozen=True, slots=True)
class ErpRef:
    erp_id: str
    created: bool  # False: this ref was already done, nothing new was written


class ErpConnector(Protocol):
    """Odoo now (M1); SAP Business One and Dynamics 365 BC later. Credit notes join with
    the credit-note saga (M2/M3), when the first caller exists."""

    async def check(self) -> ConnectionCheck: ...

    def fetch_customers(self, since: dt.datetime | None) -> AsyncIterator[CustomerDTO]: ...

    def fetch_invoices(self, since: dt.datetime | None) -> AsyncIterator[InvoiceDTO]: ...

    async def register_payment(self, payment: PaymentDTO, ref: str) -> ErpRef: ...

    async def aclose(self) -> None:
        """Close the network client (every connector holds one; the fake holds nothing)."""
