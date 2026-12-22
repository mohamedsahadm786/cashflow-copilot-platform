"""ERP sync: the tenant's customers, contacts and invoices into our tables (BLUEPRINT 9, 15).

    run_erp_sync(sessionmaker, tenant_id, connection_id, connector) -> SyncReport

It becomes the `ErpSync` Temporal workflow in 2.3; the steps stay the same:
load cursor → customers (+ contacts) → invoices (+ lines) → save cursor → (once) the
tenant's invoice number format.

**The invoice number format (P2-17).** A new company's ERP numbers invoices its own way
(Odoo: `INV/2026/00001`), not our default `INV-\\d{4}-\\d{4}`. After a sync that created
invoices, while the tenant's format is still the shipped default
(`invoice_number_pattern_source = 'default'`) and fewer than 80% of its invoice numbers fit
it, the format is read from those numbers (`numbering.infer_pattern`, the latest
`FORMAT_SAMPLE`), stored with source `erp` and audited (`invoice_number_pattern.inferred`),
in the sync's last transaction. A format from the ERP or an admin is never replaced.

**Idempotent by construction.** Every write is one upsert:

    INSERT … ON CONFLICT (tenant_id, erp_id) DO UPDATE SET …
      WHERE (the stored values) IS DISTINCT FROM (the new ones)
      RETURNING id, (xmax = 0) AS inserted

- new → inserted, a row comes back with inserted = true;
- changed → updated, a row comes back with inserted = false;
- unchanged → the WHERE is false, nothing is written and **no row comes back**, so there is
  no outbox event either. A second sync of the same data writes nothing at all.
`IS DISTINCT FROM`, not `<>`: NULL <> NULL is NULL (not true), so a plain `<>` would miss a
TRN going from NULL to a value, or report one that stayed NULL.

**Crash-safe.** Records come oldest first; each batch is one transaction that writes the
rows, their outbox events **and** the cursor. A crash loses at most the open batch, and the
next run starts from the last committed cursor. Records from the cursor's own second come
again (the connector reads "at or after"), and the upsert turns them into no-ops.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import ColumnElement, Table, delete, func, literal_column, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.connectors.base import (
    CustomerDTO,
    ErpConnector,
    InvoiceDTO,
    PermanentConnectorError,
)
from cashflow.db.enums import ActorType, ConnectionStatus, ContactRole, ContactSource
from cashflow.db.models.access import Tenant
from cashflow.db.models.customers import Contact, Customer, Invoice, InvoiceLine
from cashflow.db.models.integrations import Connection
from cashflow.events.outbox import add_event
from cashflow.invoices.numbering import FIT_SHARE, infer_pattern, share_fitting
from cashflow.matching.clean import normalise_name
from cashflow.tenancy.context import tenant_transaction

log = logging.getLogger(__name__)

BATCH = 50
FORMAT_SAMPLE = 1000  # the latest invoices whose numbers decide the format


def contact_role(title: str | None) -> ContactRole:
    t = (title or "").casefold()
    if "payable" in t or re.search(r"\bap\b", t):
        return ContactRole.AP
    if "billing" in t or "accounts" in t or "finance" in t:
        return ContactRole.BILLING
    if any(w in t for w in ("owner", "ceo", "managing director", "general manager", "founder")):
        return ContactRole.OWNER
    return ContactRole.OTHER


class SyncError(Exception):
    """The ERP data can't be stored as it is (e.g. an invoice for an unknown customer)."""


@dataclass
class SyncReport:
    customers_created: int = 0
    customers_updated: int = 0
    contacts_written: int = 0
    invoices_created: int = 0
    invoices_updated: int = 0
    events: int = 0
    cursor: dict[str, str] = field(default_factory=dict)

    @property
    def changed(self) -> int:
        return (
            self.customers_created
            + self.customers_updated
            + self.contacts_written
            + self.invoices_created
            + self.invoices_updated
        )


async def _batches[T](items: AsyncIterator[T], size: int = BATCH) -> AsyncIterator[list[T]]:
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


# ------------------------------------------------------------------ customers
_CUSTOMER_COLUMNS = (
    "name",
    "name_normalised",
    "code",
    "trn",
    "payment_terms_days",
    "preferred_language",
)


async def _upsert_customers(
    s: AsyncSession, tenant_id: uuid.UUID, rows: list[CustomerDTO], report: SyncReport
) -> None:
    table = cast(Table, Customer.__table__)
    for c in rows:
        stmt = insert(table).values(
            tenant_id=tenant_id,
            erp_id=c.erp_id,
            name=c.name,
            name_normalised=normalise_name(c.name),
            code=c.code,
            trn=c.trn,
            payment_terms_days=c.payment_terms_days,
            preferred_language=c.preferred_language.value,
        )
        upsert = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "erp_id"],
            set_={**{k: stmt.excluded[k] for k in _CUSTOMER_COLUMNS}, "updated_at": func.now()},
            where=_any_distinct(table, stmt.excluded, _CUSTOMER_COLUMNS),
        ).returning(table.c.id, literal_column("(xmax = 0)").label("inserted"))
        row = (await s.execute(upsert)).one_or_none()
        if row is not None:
            report.customers_created += row.inserted
            report.customers_updated += not row.inserted
        await _upsert_contacts(s, tenant_id, c, report)
    await _link_parents(s, rows)


async def _link_parents(s: AsyncSession, rows: list[CustomerDTO]) -> None:
    """A group parent may arrive after its child, so parents are linked after the upsert."""
    for c in rows:
        parent_id = (
            select(Customer.id).where(Customer.erp_id == c.parent_erp_id).scalar_subquery()
            if c.parent_erp_id
            else None
        )
        await s.execute(
            update(Customer)
            .where(
                Customer.erp_id == c.erp_id,
                Customer.parent_customer_id.is_distinct_from(parent_id),
            )
            .values(parent_customer_id=parent_id)
        )


_CONTACT_COLUMNS = ("name", "role")


async def _upsert_contacts(
    s: AsyncSession, tenant_id: uuid.UUID, c: CustomerDTO, report: SyncReport
) -> None:
    people = [p for p in c.contacts if p.email]
    if not people:
        return
    customer_id = (
        await s.execute(select(Customer.id).where(Customer.erp_id == c.erp_id))
    ).scalar_one()
    table = cast(Table, Contact.__table__)
    for p in people:
        stmt = insert(table).values(
            tenant_id=tenant_id,
            customer_id=customer_id,
            name=p.name,
            email=p.email,
            role=contact_role(p.title).value,
            source=ContactSource.ERP.value,  # ERP contacts are on the e-mail allowlist
        )
        upsert = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "customer_id", "email"],
            set_={k: stmt.excluded[k] for k in _CONTACT_COLUMNS},
            where=_any_distinct(table, stmt.excluded, _CONTACT_COLUMNS),
        ).returning(table.c.id)
        if (await s.execute(upsert)).one_or_none() is not None:
            report.contacts_written += 1


# ------------------------------------------------------------------ invoices
# erp_updated_at is stored but not compared: Odoo touching a record without changing it
# must not count as a change (and must not send an event).
_INVOICE_COLUMNS = (
    "customer_id",
    "number",
    "issue_date",
    "due_date",
    "currency",
    "total_amount",
    "open_amount",
    "status",
)


async def _upsert_invoices(
    s: AsyncSession, tenant_id: uuid.UUID, rows: list[InvoiceDTO], report: SyncReport
) -> None:
    erp_ids = {r.customer_erp_id for r in rows}
    found = await s.execute(
        select(Customer.erp_id, Customer.id).where(Customer.erp_id.in_(erp_ids))
    )
    customer_of = {erp_id: customer_id for erp_id, customer_id in found}
    table = cast(Table, Invoice.__table__)
    for inv in rows:
        if inv.customer_erp_id not in customer_of:
            raise SyncError(f"invoice {inv.number}: customer {inv.customer_erp_id} is not synced")
        stmt = insert(table).values(
            tenant_id=tenant_id,
            customer_id=customer_of[inv.customer_erp_id],
            erp_id=inv.erp_id,
            number=inv.number,
            issue_date=inv.issue_date,
            due_date=inv.due_date,
            currency=inv.currency,
            total_amount=inv.total_amount,
            open_amount=inv.open_amount,
            status=inv.status.value,
            erp_updated_at=inv.updated_at,
        )
        upsert = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "erp_id"],
            set_={
                **{k: stmt.excluded[k] for k in (*_INVOICE_COLUMNS, "erp_updated_at")},
                "updated_at": func.now(),
            },
            where=_any_distinct(table, stmt.excluded, _INVOICE_COLUMNS),
        ).returning(table.c.id, literal_column("(xmax = 0)").label("inserted"))
        row = (await s.execute(upsert)).one_or_none()
        if row is None:
            continue  # nothing changed: no lines rewritten, no event
        await _replace_lines(s, tenant_id, row.id, inv)
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type="ar.invoice.synced",
            aggregate_type="invoice",
            aggregate_id=row.id,
            payload={
                "invoice_id": str(row.id),
                "number": inv.number,
                "customer_id": str(customer_of[inv.customer_erp_id]),
                "total_amount": f"{inv.total_amount:.2f}",
                "open_amount": f"{inv.open_amount:.2f}",
                "currency": inv.currency,
                "status": inv.status.value,
                "due_date": inv.due_date.isoformat(),
                "change": "created" if row.inserted else "updated",
            },
        )
        report.events += 1
        report.invoices_created += row.inserted
        report.invoices_updated += not row.inserted


async def _replace_lines(
    s: AsyncSession, tenant_id: uuid.UUID, invoice_id: uuid.UUID, inv: InvoiceDTO
) -> None:
    await s.execute(delete(InvoiceLine).where(InvoiceLine.invoice_id == invoice_id))
    if inv.lines:
        await s.execute(
            insert(InvoiceLine),
            [
                {
                    "tenant_id": tenant_id,
                    "invoice_id": invoice_id,
                    "line_no": line.line_no,
                    "description": line.description,
                    "quantity": line.quantity,
                    "unit_price": line.unit_price,
                    "vat_rate": line.vat_rate,
                    "line_total": line.line_total,
                }
                for line in inv.lines
            ],
        )


# ------------------------------------------------------------------ the run
async def _save_cursor(
    s: AsyncSession, connection_id: uuid.UUID, key: str, at: dt.datetime
) -> None:
    await s.execute(
        update(Connection)
        .where(Connection.id == connection_id)
        .values(cursor=func.jsonb_set(Connection.cursor, [key], func.to_jsonb(at.isoformat())))
    )


async def run_erp_sync(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    connector: ErpConnector,
    on_batch: Callable[[], None] | None = None,
) -> SyncReport:
    """`on_batch` is called after each committed batch (the ErpSync activity heartbeats
    there, so Temporal knows a long sync is alive and a retry resumes from the cursor)."""
    async with tenant_transaction(sm, tenant_id) as s:
        cursor: dict[str, str] = (
            await s.execute(select(Connection.cursor).where(Connection.id == connection_id))
        ).scalar_one()
    since = {k: dt.datetime.fromisoformat(v) for k, v in cursor.items()}
    report = SyncReport()
    try:
        async for batch in _batches(connector.fetch_customers(since.get("customers"))):
            async with tenant_transaction(sm, tenant_id) as s:
                await _upsert_customers(s, tenant_id, batch, report)
                await _save_cursor(s, connection_id, "customers", batch[-1].updated_at)
            if on_batch is not None:
                on_batch()
        async for invoices in _batches(connector.fetch_invoices(since.get("invoices"))):
            async with tenant_transaction(sm, tenant_id) as s:
                await _upsert_invoices(s, tenant_id, invoices, report)
                await _save_cursor(s, connection_id, "invoices", invoices[-1].updated_at)
            if on_batch is not None:
                on_batch()
    except (PermanentConnectorError, SyncError) as exc:
        # Retrying won't help: mark the connection, keep what was committed, tell the caller.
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
        report.cursor = (
            await s.execute(
                update(Connection)
                .where(Connection.id == connection_id)
                .values(
                    status=ConnectionStatus.ACTIVE,
                    last_error=None,
                    last_error_at=None,
                    last_synced_at=func.now(),
                )
                .returning(Connection.cursor)
            )
        ).scalar_one()
        if report.changed:
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="erp.synced",
                subject_type="connection",
                subject_id=connection_id,
                details={
                    "customers_created": report.customers_created,
                    "customers_updated": report.customers_updated,
                    "contacts_written": report.contacts_written,
                    "invoices_created": report.invoices_created,
                    "invoices_updated": report.invoices_updated,
                    "events": report.events,
                },
            )
        if report.invoices_created:
            await adopt_erp_invoice_format(s, tenant_id)
    log.info(
        "erp sync done",
        extra={"tenant_id": str(tenant_id), "changed": report.changed, "events": report.events},
    )
    return report


async def adopt_erp_invoice_format(s: AsyncSession, tenant_id: uuid.UUID) -> str | None:
    """Read the tenant's invoice number format from its invoices, once (see the module
    docstring). Returns the new format, or None when nothing changed. Locks the tenant row,
    so two syncs at once decide once."""
    tenant = (
        await s.execute(
            select(Tenant.invoice_number_pattern, Tenant.invoice_number_pattern_source)
            .where(Tenant.id == tenant_id)
            .with_for_update()
        )
    ).one()
    if tenant.invoice_number_pattern_source != "default":
        return None
    numbers = list(
        await s.scalars(
            select(Invoice.number)
            .order_by(Invoice.issue_date.desc(), Invoice.number.desc())
            .limit(FORMAT_SAMPLE)
        )
    )
    if share_fitting(numbers, tenant.invoice_number_pattern) >= FIT_SHARE:
        return None
    pattern = infer_pattern(numbers)
    if pattern is None or pattern == tenant.invoice_number_pattern:
        return None
    await s.execute(
        update(Tenant)
        .where(Tenant.id == tenant_id)
        .values(invoice_number_pattern=pattern, invoice_number_pattern_source="erp")
    )
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action="invoice_number_pattern.inferred",
        subject_type="tenant",
        subject_id=tenant_id,
        details={
            "before": {"pattern": tenant.invoice_number_pattern, "source": "default"},
            "after": {"pattern": pattern, "source": "erp"},
            "invoices_read": len(numbers),
            "share_fitting": round(share_fitting(numbers, pattern), 4),
        },
    )
    log.info("invoice number format read from the ERP", extra={"tenant_id": str(tenant_id)})
    return pattern
