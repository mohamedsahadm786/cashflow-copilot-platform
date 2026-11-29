"""CRM sync: linked accounts, their contacts and deals into our tables (phase 4.0, ADR-021).

    run_crm_sync(sessionmaker, tenant_id, connection_id, connector) -> CrmSyncReport
    reconcile_open_opportunities(sessionmaker, tenant_id, connection_id, connector) -> int

The `CrmSync` workflow runs the first every 15 minutes, then the hold rule
(`cashflow.crm.holds`); `SalesHoldReview` runs the second once a day, then the hold rule.

Steps: accounts → (backfill newly linked accounts) → contacts → opportunities. Built like the
ERP sync (`sync/erp.py`), for the same two guarantees:
- **Idempotent**: one upsert per record, `ON CONFLICT … DO UPDATE … WHERE (stored values) IS
  DISTINCT FROM (new ones)`: an unchanged record writes nothing, so a second sync reports 0
  changes. The CRM sync itself writes no outbox events; the hold rule writes one per hold
  opened or released, in the same transaction as the hold.
- **Crash-safe**: records come oldest first; each batch is one transaction holding its rows
  **and** its cursor. A crash loses at most the open batch; the next run starts from the
  last committed cursor ("at or after": the repeats are no-ops).

**Linking** (the user's decision, 29 Nov 2026): an account is ours when its External ID
`Cashflow_Customer_Code__c` equals exactly one customer's `code`. Without a code, with an
unknown code, with a code two customers share, or claiming a customer another account already
links: **ignored, counted** (`accounts_unlinked`), never an error. An account that loses its
link (code removed or changed, account deleted) loses its relationship row and contacts,
and its deals get `customer_id = NULL` (the hold rule then releases their holds as
`unlinked`). A newly linked account's contacts and open deals are read in full (a
**backfill**): their own timestamps did not move when the account got its code. The list of
accounts still to backfill is saved in the cursor with the accounts batch, so a crash
between the two can't lose it.

**CRM contacts are information only**: they go to `crm_contacts`, never to `contacts` (the
outbound allowlist and the sender gate's list).

**API budget**: when the org has used 80 % of its daily allocation the connector raises
`ApiBudgetLow`; the sync stops with what it committed, reports `throttled`, and leaves the
connection `active` (the next run carries on from the cursor).
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    Table,
    Text,
    all_,
    delete,
    func,
    literal,
    literal_column,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.connectors.base import (
    CrmAccountDTO,
    CrmConnector,
    CrmContactDTO,
    CrmOpportunityDTO,
    PermanentConnectorError,
)
from cashflow.connectors.salesforce.client import ApiBudgetLow
from cashflow.db.enums import ActorType, ConnectionStatus
from cashflow.db.models.crm import CrmContact, CrmOpportunity, CustomerRelationship
from cashflow.db.models.customers import Customer
from cashflow.db.models.integrations import Connection
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

BATCH = 200  # records per transaction (= one Salesforce page of our size, roughly)
BACKFILL_KEY = "backfill"


@dataclass
class CrmSyncReport:
    accounts_linked: int = 0  # relationship rows created or changed
    accounts_unlinked: int = 0  # accounts seen without a valid link: ignored
    relationships_removed: int = 0  # accounts that lost their link
    contacts_written: int = 0
    contacts_removed: int = 0
    opportunities_written: int = 0
    opportunities_skipped: int = 0  # on an account that is not linked
    throttled: bool = False  # stopped early: the org's API budget
    cursor: dict[str, Any] = field(default_factory=dict)

    @property
    def changed(self) -> int:
        return (
            self.accounts_linked
            + self.relationships_removed
            + self.contacts_written
            + self.contacts_removed
            + self.opportunities_written
        )


async def _batches[T](items: AsyncIterator[T], size: int) -> AsyncIterator[list[T]]:
    batch: list[T] = []
    async for item in items:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def _any_distinct(table: Any, excluded: Any, columns: Sequence[str]) -> ColumnElement[bool]:
    return or_(*(table.c[c].is_distinct_from(excluded[c]) for c in columns))


async def _codes(s: AsyncSession) -> dict[str, uuid.UUID]:
    """code → customer id, for codes that name exactly one customer (RLS: this tenant)."""
    rows = (
        await s.execute(select(Customer.code, Customer.id).where(Customer.code.is_not(None)))
    ).all()
    seen = Counter(code for code, _ in rows)
    return {code: cid for code, cid in rows if code is not None and seen[code] == 1}


async def _linked(s: AsyncSession, connection_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """crm account id → customer id, for this connection's linked accounts."""
    rows = await s.execute(
        select(CustomerRelationship.crm_account_id, CustomerRelationship.customer_id).where(
            CustomerRelationship.connection_id == connection_id
        )
    )
    return {a: c for a, c in rows}


async def _save_cursor(s: AsyncSession, connection_id: uuid.UUID, key: str, value: Any) -> None:
    await s.execute(
        update(Connection)
        .where(Connection.id == connection_id)
        # The value is bound as typed JSONB (a str cursor or a list of account ids):
        # `to_jsonb($n)` on an untyped parameter fails in Postgres ("could not determine
        # polymorphic type"), found by CI on the backfill list.
        .values(cursor=func.jsonb_set(Connection.cursor, [key], literal(value, JSONB)))
    )


async def _cursor(s: AsyncSession, connection_id: uuid.UUID) -> dict[str, Any]:
    found: dict[str, Any] = (
        await s.execute(select(Connection.cursor).where(Connection.id == connection_id))
    ).scalar_one()
    return found


# ------------------------------------------------------------------ accounts
_RELATIONSHIP_COLUMNS = (
    "customer_id",
    "account_name",
    "owner_name",
    "owner_email",
    "rating",
    "account_type",
)


async def _unlink(s: AsyncSession, connection_id: uuid.UUID, crm_account_id: str) -> bool:
    """The account lost its link: its relationship and contacts go, its deals keep their row
    with no customer (a hold on one is released by the hold rule as `unlinked`)."""
    gone = await s.execute(
        delete(CustomerRelationship)
        .where(
            CustomerRelationship.connection_id == connection_id,
            CustomerRelationship.crm_account_id == crm_account_id,
        )
        .returning(CustomerRelationship.id)
    )
    if gone.one_or_none() is None:
        return False
    await s.execute(
        delete(CrmContact).where(
            CrmContact.connection_id == connection_id, CrmContact.crm_account_id == crm_account_id
        )
    )
    await s.execute(
        update(CrmOpportunity)
        .where(
            CrmOpportunity.connection_id == connection_id,
            CrmOpportunity.crm_account_id == crm_account_id,
            CrmOpportunity.customer_id.is_not(None),
        )
        .values(customer_id=None, updated_at=func.now())
    )
    return True


async def _upsert_accounts(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    rows: list[CrmAccountDTO],
    codes: dict[str, uuid.UUID],
    report: CrmSyncReport,
) -> list[str]:
    """Returns the accounts that became linked (or now link another customer): to backfill."""
    linked = await _linked(s, connection_id)
    customer_of_account = {c: a for a, c in linked.items()}
    table = cast(Table, CustomerRelationship.__table__)
    newly: list[str] = []
    for a in rows:
        customer_id = codes.get(a.customer_code) if a.customer_code else None
        holder = customer_of_account.get(customer_id) if customer_id else None
        if customer_id is None or (holder is not None and holder != a.crm_id):
            report.accounts_unlinked += 1  # no code, unknown, ambiguous, or already taken
            if await _unlink(s, connection_id, a.crm_id):
                report.relationships_removed += 1
                lost = linked.pop(a.crm_id, None)
                if lost is not None:
                    customer_of_account.pop(lost, None)
            continue
        before = linked.get(a.crm_id)
        stmt = insert(table).values(
            tenant_id=tenant_id,
            connection_id=connection_id,
            customer_id=customer_id,
            crm_account_id=a.crm_id,
            account_name=a.name,
            owner_name=a.owner_name,
            owner_email=a.owner_email,
            rating=a.rating,
            account_type=a.account_type,
            crm_updated_at=a.updated_at,
        )
        upsert = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "connection_id", "crm_account_id"],
            set_={
                **{k: stmt.excluded[k] for k in (*_RELATIONSHIP_COLUMNS, "crm_updated_at")},
                "synced_at": func.now(),
                "updated_at": func.now(),
            },
            where=_any_distinct(table, stmt.excluded, _RELATIONSHIP_COLUMNS),
        ).returning(table.c.id, literal_column("(xmax = 0)").label("inserted"))
        if (await s.execute(upsert)).one_or_none() is None:
            continue
        report.accounts_linked += 1
        linked[a.crm_id] = customer_id
        customer_of_account[customer_id] = a.crm_id
        if before != customer_id:
            if before is not None:  # the code now names another customer: move its rows
                await s.execute(
                    delete(CrmContact).where(
                        CrmContact.connection_id == connection_id,
                        CrmContact.crm_account_id == a.crm_id,
                    )
                )
                await s.execute(
                    update(CrmOpportunity)
                    .where(
                        CrmOpportunity.connection_id == connection_id,
                        CrmOpportunity.crm_account_id == a.crm_id,
                    )
                    .values(customer_id=customer_id, updated_at=func.now())
                )
            newly.append(a.crm_id)
    return newly


# ------------------------------------------------------------------ contacts
_CONTACT_COLUMNS = ("customer_id", "crm_account_id", "name", "email", "title")


async def _upsert_contacts(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    rows: list[CrmContactDTO],
    report: CrmSyncReport,
) -> None:
    linked = await _linked(s, connection_id)
    table = cast(Table, CrmContact.__table__)
    for c in rows:
        customer_id = linked.get(c.account_crm_id)
        if c.deleted or customer_id is None:
            gone = await s.execute(
                delete(CrmContact)
                .where(
                    CrmContact.connection_id == connection_id, CrmContact.crm_contact_id == c.crm_id
                )
                .returning(CrmContact.id)
            )
            report.contacts_removed += len(gone.all())
            continue
        stmt = insert(table).values(
            tenant_id=tenant_id,
            connection_id=connection_id,
            customer_id=customer_id,
            crm_contact_id=c.crm_id,
            crm_account_id=c.account_crm_id,
            name=c.name,
            email=c.email,
            title=c.title,
            crm_updated_at=c.updated_at,
        )
        upsert = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "connection_id", "crm_contact_id"],
            set_={
                **{k: stmt.excluded[k] for k in (*_CONTACT_COLUMNS, "crm_updated_at")},
                "updated_at": func.now(),
            },
            where=_any_distinct(table, stmt.excluded, _CONTACT_COLUMNS),
        ).returning(table.c.id)
        if (await s.execute(upsert)).one_or_none() is not None:
            report.contacts_written += 1


# ------------------------------------------------------------------ opportunities
# crm_updated_at is stored, not compared: the CRM touching a record without changing what we
# keep must not count as a change.
_OPPORTUNITY_COLUMNS = (
    "customer_id",
    "crm_account_id",
    "name",
    "amount",
    "currency",
    "stage_name",
    "close_date",
    "is_closed",
    "is_won",
    "deleted_at",
)


async def _upsert_opportunities(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    rows: list[CrmOpportunityDTO],
    report: CrmSyncReport,
) -> None:
    linked = await _linked(s, connection_id)
    table = cast(Table, CrmOpportunity.__table__)
    stored = set(
        (
            await s.execute(
                select(CrmOpportunity.crm_opportunity_id).where(
                    CrmOpportunity.connection_id == connection_id,
                    CrmOpportunity.crm_opportunity_id.in_([o.crm_id for o in rows]),
                )
            )
        ).scalars()
    )
    for o in rows:
        customer_id = linked.get(o.account_crm_id)
        if o.crm_id not in stored and (customer_id is None or o.deleted or o.is_closed):
            # Not ours and never was, or deleted or closed before we ever saw it: it can't
            # hold anything, so nothing to keep (the first sync reads open deals only, too).
            report.opportunities_skipped += customer_id is None
            continue
        stmt = insert(table).values(
            tenant_id=tenant_id,
            connection_id=connection_id,
            customer_id=customer_id,
            crm_opportunity_id=o.crm_id,
            crm_account_id=o.account_crm_id,
            name=o.name,
            amount=o.amount,
            currency=o.currency,
            stage_name=o.stage_name,
            close_date=o.close_date,
            is_closed=o.is_closed,
            is_won=o.is_won,
            crm_updated_at=o.updated_at,
            # Deleted: the time we learned it (kept on repeats: COALESCE below).
            deleted_at=func.now() if o.deleted else None,
        )
        excluded = stmt.excluded
        upsert = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "connection_id", "crm_opportunity_id"],
            set_={
                **{k: excluded[k] for k in _OPPORTUNITY_COLUMNS if k != "deleted_at"},
                "crm_updated_at": excluded.crm_updated_at,
                "deleted_at": func.coalesce(table.c.deleted_at, excluded.deleted_at)
                if o.deleted
                else None,
                "updated_at": func.now(),
            },
            where=or_(
                _any_distinct(
                    table, excluded, [c for c in _OPPORTUNITY_COLUMNS if c != "deleted_at"]
                ),
                table.c.deleted_at.is_(None) if o.deleted else table.c.deleted_at.is_not(None),
            ),
        ).returning(table.c.id)
        if (await s.execute(upsert)).one_or_none() is not None:
            report.opportunities_written += 1


# ------------------------------------------------------------------ the run
async def _step[T](
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    items: AsyncIterator[T],
    write: Callable[[AsyncSession, list[T]], Any],
    cursor_key: str | None,
    on_batch: Callable[[], None] | None,
    batch: int,
) -> None:
    async for rows in _batches(items, batch):
        async with tenant_transaction(sm, tenant_id) as s:
            await write(s, rows)
            if cursor_key is not None:
                last: dt.datetime = getattr(rows[-1], "updated_at")  # noqa: B009
                await _save_cursor(s, connection_id, cursor_key, last.isoformat())
        if on_batch is not None:
            on_batch()


async def run_crm_sync(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    connector: CrmConnector,
    *,
    on_batch: Callable[[], None] | None = None,
    batch: int = BATCH,
) -> CrmSyncReport:
    """`on_batch` is called after each committed batch (the activity heartbeats there)."""
    async with tenant_transaction(sm, tenant_id) as s:
        cursor = await _cursor(s, connection_id)
        codes = await _codes(s)
    since = {
        k: dt.datetime.fromisoformat(v)
        for k, v in cursor.items()
        if k in ("accounts", "contacts", "opportunities") and isinstance(v, str)
    }
    pending: list[str] = list(cursor.get(BACKFILL_KEY) or [])
    report = CrmSyncReport()

    async def accounts(s: AsyncSession, rows: list[CrmAccountDTO]) -> None:
        newly = await _upsert_accounts(s, tenant_id, connection_id, rows, codes, report)
        pending.extend(i for i in newly if i not in pending)
        await _save_cursor(s, connection_id, BACKFILL_KEY, pending)

    async def contacts(s: AsyncSession, rows: list[CrmContactDTO]) -> None:
        await _upsert_contacts(s, tenant_id, connection_id, rows, report)

    async def opportunities(s: AsyncSession, rows: list[CrmOpportunityDTO]) -> None:
        await _upsert_opportunities(s, tenant_id, connection_id, rows, report)

    first_sync = "accounts" not in since
    try:
        await _step(
            sm, tenant_id, connection_id, connector.fetch_accounts(since.get("accounts")),
            accounts, "accounts", on_batch, batch,
        )  # fmt: skip
        if pending and not first_sync:
            # The accounts linked since the last run: their contacts and open deals in full.
            await _step(
                sm, tenant_id, connection_id, connector.fetch_contacts(None, pending),
                contacts, None, on_batch, batch,
            )  # fmt: skip
            await _step(
                sm, tenant_id, connection_id, connector.fetch_opportunities(None, pending),
                opportunities, None, on_batch, batch,
            )  # fmt: skip
        # (On the first sync the incremental reads below already cover every linked account.)
        async with tenant_transaction(sm, tenant_id) as s:
            pending.clear()
            await _save_cursor(s, connection_id, BACKFILL_KEY, pending)
        await _step(
            sm, tenant_id, connection_id, connector.fetch_contacts(since.get("contacts")),
            contacts, "contacts", on_batch, batch,
        )  # fmt: skip
        await _step(
            sm, tenant_id, connection_id,
            connector.fetch_opportunities(since.get("opportunities")),
            opportunities, "opportunities", on_batch, batch,
        )  # fmt: skip
    except ApiBudgetLow:
        report.throttled = True  # committed batches stay; the next run carries on
    except PermanentConnectorError as exc:
        async with tenant_transaction(sm, tenant_id) as s:
            await s.execute(
                update(Connection)
                .where(Connection.id == connection_id)
                .values(
                    status=ConnectionStatus.ERROR, last_error=str(exc), last_error_at=func.now()
                )
            )
        raise
    async with tenant_transaction(sm, tenant_id) as s:
        values: dict[str, Any] = {
            "status": ConnectionStatus.ACTIVE,
            "last_error": None,
            "last_error_at": None,
        }
        if not report.throttled:
            values["last_synced_at"] = func.now()
        report.cursor = (
            await s.execute(
                update(Connection)
                .where(Connection.id == connection_id)
                .values(**values)
                .returning(Connection.cursor)
            )
        ).scalar_one()
        if report.changed or report.throttled:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="crm.synced",
                subject_type="connection",
                subject_id=connection_id,
                details={
                    "accounts_linked": report.accounts_linked,
                    "accounts_unlinked": report.accounts_unlinked,
                    "relationships_removed": report.relationships_removed,
                    "contacts_written": report.contacts_written,
                    "contacts_removed": report.contacts_removed,
                    "opportunities_written": report.opportunities_written,
                    "opportunities_skipped": report.opportunities_skipped,
                    "throttled": report.throttled,
                },
            )
    log.info(
        "crm sync done",
        extra={
            "tenant_id": str(tenant_id),
            "changed": report.changed,
            "throttled": report.throttled,
        },
    )
    return report


async def reconcile_open_opportunities(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    connector: CrmConnector,
) -> int:
    """The daily check: an open deal we hold that the CRM no longer lists as open on a linked
    account was deleted past the recycle bin (incremental reads can't see that): mark it
    deleted. A deal that is merely closed or moved is corrected by the next sync anyway."""
    open_ids = sorted(await connector.open_opportunity_ids())
    async with tenant_transaction(sm, tenant_id) as s:
        gone = await s.execute(
            update(CrmOpportunity)
            .where(
                CrmOpportunity.connection_id == connection_id,
                CrmOpportunity.is_closed.is_(False),
                CrmOpportunity.deleted_at.is_(None),
                CrmOpportunity.customer_id.is_not(None),
                # `<> ALL(array)`: one parameter however many deals the org has.
                CrmOpportunity.crm_opportunity_id != all_(literal(open_ids, ARRAY(Text))),
            )
            .values(deleted_at=func.now(), updated_at=func.now())
            .returning(CrmOpportunity.id)
        )
        count = len(gone.all())
        if count:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="crm.opportunities_gone",
                subject_type="connection",
                subject_id=connection_id,
                details={"count": count},
            )
    return count
