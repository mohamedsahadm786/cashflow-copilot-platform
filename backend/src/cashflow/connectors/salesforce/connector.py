"""The Salesforce CRM connector (phase 4.0, ADR-021): SOQL reads mapped to our CRM DTOs.

What is read (read only, as the integration user):
- **Account**: Id, Name, Owner.Name, Owner.Email, Rating, Type, `Cashflow_Customer_Code__c`
  (the External ID = our customer `code`), SystemModstamp, IsDeleted;
- **Contact** of linked accounts: Id, AccountId, Name, Email, Title (information only);
- **Opportunity** of linked accounts: Id, AccountId, Name, Amount, StageName, CloseDate,
  IsClosed, IsWon, SystemModstamp, IsDeleted, and `CurrencyIsoCode` when the org has
  multiple currencies (otherwise every amount is in the org's one currency, read once at
  connect time from `Organization.DefaultCurrencyIsoCode`).

**Incremental, "at or after".** `WHERE SystemModstamp >= <cursor> ORDER BY SystemModstamp, Id`
through `queryAll` (so a deletion shows up as `IsDeleted = true`). `>=`, not `>`: several
records can share one timestamp, and a sync that committed a page ending inside such a group
must read the rest of the group again after a crash; the upsert turns the repeats into
no-ops (the rule of every connector, `connectors/base.py`). SystemModstamp, not
LastModifiedDate: it also moves on system changes (a roll-up, an owner reassignment).

**First sync** (no cursor): every account (to count the unlinked ones; they are not stored),
and only the *open* deals and the contacts of linked accounts. An account linked later gets
its contacts and open deals in a backfill (`account_ids`), because its children's own
timestamps did not move when the account got its code.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import AsyncIterator, Sequence
from decimal import Decimal
from typing import Any

from cashflow.connectors.base import (
    ConnectionCheck,
    CrmAccountDTO,
    CrmContactDTO,
    CrmOpportunityDTO,
    PermanentConnectorError,
)
from cashflow.connectors.salesforce.client import SalesforceApiError, SalesforceClient

EXTERNAL_ID = "Cashflow_Customer_Code__c"
LINKED = f"Account.{EXTERNAL_ID} != null"
ACCOUNT_FIELDS = (
    f"Id, Name, Owner.Name, Owner.Email, Rating, Type, {EXTERNAL_ID}, SystemModstamp, IsDeleted"
)
CONTACT_FIELDS = "Id, AccountId, Name, Email, Title, SystemModstamp, IsDeleted"
OPPORTUNITY_FIELDS = (
    "Id, AccountId, Name, Amount, StageName, CloseDate, IsClosed, IsWon, SystemModstamp, IsDeleted"
)
ORDER = "ORDER BY SystemModstamp, Id"
ID = re.compile(r"^[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?$")
CHUNK = 200  # ids per IN (...): far below SOQL's 100,000-character limit
CENT = Decimal("0.01")


def soql_datetime(at: dt.datetime) -> str:
    """A SOQL dateTime literal (UTC, milliseconds): 2026-11-10T08:00:00.000Z."""
    utc = at.astimezone(dt.UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def soql_ids(ids: Sequence[str]) -> str:
    """('id1','id2'): only well-formed Salesforce ids, so nothing can break out of the quote."""
    for i in ids:
        if not ID.match(i):
            raise PermanentConnectorError("salesforce: not a record id")
    return "(" + ",".join(f"'{i}'" for i in ids) + ")"


def parse_time(value: str) -> dt.datetime:
    """Salesforce's 2026-11-10T08:00:00.000+0000 → an aware UTC datetime."""
    return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f%z").astimezone(dt.UTC)


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _email(value: Any) -> str | None:
    text = _text(value)
    return text.lower() if text and "@" in text else None


def _money(value: Any) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(CENT)


class SalesforceConnector:
    def __init__(
        self,
        client: SalesforceClient,
        *,
        multi_currency: bool = False,
        corporate_currency: str | None = None,
    ) -> None:
        self.client = client
        self._multi, self._currency = multi_currency, corporate_currency

    async def aclose(self) -> None:
        await self.client.aclose()

    async def check(self) -> ConnectionCheck:
        """One token and one query: the credentials work and the integration user can read
        accounts (and our External ID field: a missing field or field-level access fails)."""
        linked = await self.client.count(f"SELECT COUNT() FROM Account WHERE {EXTERNAL_ID} != null")
        usage = self.client.usage
        used = f", API usage {usage.used}/{usage.limit}" if usage else ""
        return ConnectionCheck(
            True, f"Salesforce {self.client.api_version}, {linked} linked accounts{used}"
        )

    async def detect_currency(self) -> tuple[bool, str | None]:
        """(multi-currency?, the org's corporate currency or None if it can't be read)."""
        try:
            await self.client.count("SELECT COUNT() FROM Opportunity WHERE CurrencyIsoCode != null")
            multi = True
        except SalesforceApiError as exc:
            if exc.error_code != "INVALID_FIELD":
                raise
            multi = False
        try:
            async for page in self.client.query_pages(
                "SELECT DefaultCurrencyIsoCode FROM Organization"
            ):
                for row in page:
                    code = _text(row.get("DefaultCurrencyIsoCode"))
                    return multi, code.upper() if code else None
        except SalesforceApiError:
            pass  # no access to Organization: every deal's currency stays unknown (a task)
        return multi, None

    # ---------------------------------------------------------------- reads
    async def _rows(self, soql: str, *, include_deleted: bool) -> AsyncIterator[dict[str, Any]]:
        async for page in self.client.query_pages(soql, include_deleted=include_deleted):
            for row in page:
                yield row

    async def fetch_accounts(self, since: dt.datetime | None) -> AsyncIterator[CrmAccountDTO]:
        where = f" WHERE SystemModstamp >= {soql_datetime(since)}" if since else ""
        soql = f"SELECT {ACCOUNT_FIELDS} FROM Account{where} {ORDER}"
        async for r in self._rows(soql, include_deleted=since is not None):
            owner = r.get("Owner") or {}
            code = _text(r.get(EXTERNAL_ID))
            yield CrmAccountDTO(
                crm_id=r["Id"],
                name=_text(r.get("Name")) or r["Id"],
                customer_code=None if r.get("IsDeleted") else code,
                owner_name=_text(owner.get("Name")),
                owner_email=_email(owner.get("Email")),
                rating=_text(r.get("Rating")),
                account_type=_text(r.get("Type")),
                updated_at=parse_time(r["SystemModstamp"]),
            )

    def _scoped(
        self, obj: str, fields: str, since: dt.datetime | None, extra: str = ""
    ) -> list[tuple[str, bool]]:
        """The SOQL statements (with queryAll or not) for an incremental read."""
        if since is not None:
            return [
                (
                    f"SELECT {fields} FROM {obj} WHERE SystemModstamp >= {soql_datetime(since)} "
                    f"{ORDER}",
                    True,
                )
            ]
        return [(f"SELECT {fields} FROM {obj} WHERE {LINKED}{extra} {ORDER}", False)]

    def _for_accounts(
        self, obj: str, fields: str, account_ids: Sequence[str], extra: str = ""
    ) -> list[tuple[str, bool]]:
        ids = list(account_ids)
        return [
            (
                f"SELECT {fields} FROM {obj} WHERE AccountId IN {soql_ids(ids[i : i + CHUNK])}"
                f"{extra} {ORDER}",
                False,
            )
            for i in range(0, len(ids), CHUNK)
        ]

    async def fetch_contacts(
        self, since: dt.datetime | None, account_ids: Sequence[str] | None = None
    ) -> AsyncIterator[CrmContactDTO]:
        statements = (
            self._for_accounts("Contact", CONTACT_FIELDS, account_ids)
            if account_ids is not None
            else self._scoped("Contact", CONTACT_FIELDS, since)
        )
        for soql, deleted_too in statements:
            async for r in self._rows(soql, include_deleted=deleted_too):
                if not r.get("AccountId"):
                    continue  # a private contact (no account): nothing to link
                yield CrmContactDTO(
                    crm_id=r["Id"],
                    account_crm_id=r["AccountId"],
                    name=_text(r.get("Name")) or r["Id"],
                    email=_email(r.get("Email")),
                    title=_text(r.get("Title")),
                    updated_at=parse_time(r["SystemModstamp"]),
                    deleted=bool(r.get("IsDeleted")),
                )

    async def fetch_opportunities(
        self, since: dt.datetime | None, account_ids: Sequence[str] | None = None
    ) -> AsyncIterator[CrmOpportunityDTO]:
        fields = OPPORTUNITY_FIELDS + (", CurrencyIsoCode" if self._multi else "")
        statements = (
            self._for_accounts("Opportunity", fields, account_ids, " AND IsClosed = false")
            if account_ids is not None
            else self._scoped("Opportunity", fields, since, " AND IsClosed = false")
        )
        for soql, deleted_too in statements:
            async for r in self._rows(soql, include_deleted=deleted_too):
                if not r.get("AccountId"):
                    continue
                currency = _text(r.get("CurrencyIsoCode")) if self._multi else self._currency
                close = r.get("CloseDate")
                yield CrmOpportunityDTO(
                    crm_id=r["Id"],
                    account_crm_id=r["AccountId"],
                    name=_text(r.get("Name")) or r["Id"],
                    amount=_money(r.get("Amount")),
                    currency=currency.upper() if currency else None,
                    stage_name=_text(r.get("StageName")) or "",
                    close_date=dt.date.fromisoformat(close) if isinstance(close, str) else None,
                    is_closed=bool(r.get("IsClosed")),
                    is_won=bool(r.get("IsWon")),
                    updated_at=parse_time(r["SystemModstamp"]),
                    deleted=bool(r.get("IsDeleted")),
                )

    async def open_opportunity_ids(self) -> set[str]:
        soql = f"SELECT Id FROM Opportunity WHERE IsClosed = false AND {LINKED} ORDER BY Id"
        return {r["Id"] async for r in self._rows(soql, include_deleted=False)}
