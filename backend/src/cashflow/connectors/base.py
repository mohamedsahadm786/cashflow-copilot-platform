"""What every ERP connector promises (docs/BLUEPRINT.md section 15).

Rules for every connector:
- It returns **our** DTOs below. No Odoo (or SAP, or Dynamics) field names leak past
  `cashflow/connectors/`, so the rest of the app never changes when a new ERP is added.
- It raises only two errors: `TransientConnectorError` (worth retrying: timeouts, 5xx, 429)
  or `PermanentConnectorError` (retrying won't help: bad key, no access, bad request).
- Reads are incremental: `fetch_*(since)` returns what changed at or after `since`, oldest
  first, so the caller can save the newest `updated_at` as its cursor. Seeing a record twice
  is fine (the sync upserts); missing one is not, which is why it is "at or after".
- Writes take a `ref` (our event id; for a credit note the dispute's number): calling twice
  with the same ref must not pay or credit twice. The connector looks the ref up first.

Money is `Decimal` with 2 places; times are UTC.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Sequence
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
    # The ERP's own reference for the customer (Odoo `ref`; 4.0): the CRM links by it.
    code: str | None = None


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
class CreditNoteDTO:
    """A credit note against one customer invoice (3.7): the legal document is the ERP's."""

    invoice_erp_id: str
    amount: Decimal  # VAT-inclusive, as the invoice's amounts; > 0, ≤ what it still owes
    reason: str  # shown on the document, e.g. "Damaged goods: dispute D-2026-0001"


@dataclass(frozen=True, slots=True)
class ErpRef:
    erp_id: str
    created: bool  # False: this ref was already done, nothing new was written
    number: str | None = None  # the document's number in the ERP, when it has one


class ErpConnector(Protocol):
    """Odoo now (M1); SAP Business One and Dynamics 365 BC later. `create_credit_note`
    joined with its first caller, the credit-note saga (3.7)."""

    async def check(self) -> ConnectionCheck: ...

    def fetch_customers(self, since: dt.datetime | None) -> AsyncIterator[CustomerDTO]: ...

    def fetch_invoices(self, since: dt.datetime | None) -> AsyncIterator[InvoiceDTO]: ...

    async def register_payment(self, payment: PaymentDTO, ref: str) -> ErpRef: ...

    async def create_credit_note(self, credit: CreditNoteDTO, ref: str) -> ErpRef:
        """A posted credit note for the invoice, `ref` (the dispute's number) on it. Looked
        up by `ref` first: a repeat returns the existing one with `created=False`. More than
        the invoice still owes, or an invoice not open → `PermanentConnectorError` (nothing
        was created)."""
        ...

    async def aclose(self) -> None:
        """Close the network client (every connector holds one; the fake holds nothing)."""


# ------------------------------------------------------------------ the CRM (phase 4.0)
@dataclass(frozen=True, slots=True)
class CrmAccountDTO:
    """A CRM account. `customer_code` is the External ID that links it to our customer
    (Salesforce `Cashflow_Customer_Code__c`); None = not linked (the sync ignores it)."""

    crm_id: str
    name: str
    customer_code: str | None
    owner_name: str | None  # our salesperson for the account
    owner_email: str | None
    rating: str | None
    account_type: str | None
    updated_at: dt.datetime


@dataclass(frozen=True, slots=True)
class CrmContactDTO:
    """A person on a CRM account: information only (never the email allowlist)."""

    crm_id: str
    account_crm_id: str
    name: str
    email: str | None  # lower-cased
    title: str | None
    updated_at: dt.datetime
    deleted: bool = False


@dataclass(frozen=True, slots=True)
class CrmOpportunityDTO:
    crm_id: str
    account_crm_id: str
    name: str
    amount: Decimal | None
    currency: str | None  # ISO 4217: the deal's, or the org's single currency; None = unknown
    stage_name: str
    close_date: dt.date | None
    is_closed: bool
    is_won: bool
    updated_at: dt.datetime
    deleted: bool = False


class CrmConnector(Protocol):
    """Salesforce now (4.0). Read only. Same rules as the ERP connectors: our DTOs, two
    errors, incremental reads "at or after" `since`, oldest first."""

    async def check(self) -> ConnectionCheck: ...

    def fetch_accounts(self, since: dt.datetime | None) -> AsyncIterator[CrmAccountDTO]: ...

    def fetch_contacts(
        self, since: dt.datetime | None, account_ids: Sequence[str] | None = None
    ) -> AsyncIterator[CrmContactDTO]:
        """Changed contacts (deleted ones too, `deleted=True`), or with `account_ids` every
        current contact of those accounts (a newly linked account's backfill)."""
        ...

    def fetch_opportunities(
        self, since: dt.datetime | None, account_ids: Sequence[str] | None = None
    ) -> AsyncIterator[CrmOpportunityDTO]:
        """Changed deals (deleted ones too); no `since` = the open deals of linked accounts;
        `account_ids` = every open deal of those accounts."""
        ...

    async def open_opportunity_ids(self) -> set[str]:
        """Every open deal's id on a linked account (the daily check for hard deletes)."""
        ...

    async def aclose(self) -> None: ...
