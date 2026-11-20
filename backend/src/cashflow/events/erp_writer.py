"""The `erp-writer` consumer: every payment we apply is registered in the tenant's ERP
(BLUEPRINT 10.5; phase 2.3d, 20 Nov 2026).

    ar.payment.applied  →  ErpConnector.register_payment(invoice, amount, value date, ref=event_id)

One road for every payment: an exact match the rules applied on their own and a proposal a
person approved both write the same event, so both reach the ERP the same way.

**Safe to repeat.** The ref is the event id, and the connector looks a payment up by its ref
before creating one (`register_payment`): a redelivered event, or a retry after the call
succeeded but our commit failed, finds the existing payment and creates nothing.

**When the ERP says no** (`PermanentConnectorError`: the invoice was paid, credited or
cancelled in the ERP meanwhile, or the payment is more than it still owes), retrying can't
help. The delivery is done and a `manual_action` task asks a controller to look: our books
and the ERP disagree, and a person decides which is right. A temporary error (the ERP is
down, a timeout) is raised, so the bus retries it (2 s, 10 s, then `dead`).

A tenant with no ERP connection has nothing to write to: the event is done.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.audit import log as audit
from cashflow.connectors.base import ErpConnector, PaymentDTO, PermanentConnectorError
from cashflow.db.enums import ActorType, ArTaskKind, ConnectionKind, ConnectionStatus, Role
from cashflow.db.models.cash import BankLine
from cashflow.db.models.customers import ArTask, Invoice
from cashflow.db.models.integrations import Connection
from cashflow.events.bus import Event
from cashflow.security.envelope import Kms
from cashflow.sync.connections import open_erp_connector

log = logging.getLogger(__name__)

MEMO_CHARS = 200  # the bank reference, shortened, shown next to the payment in the ERP

# Opens the tenant's ERP connector inside the event's tenant transaction (None: no ERP).
OpenErp = Callable[[AsyncSession, uuid.UUID], Awaitable[ErpConnector | None]]


def connection_opener(kms: Kms, *, allow_fake: bool) -> OpenErp:
    """v1: one ERP per tenant, its oldest connection that isn't disabled."""

    async def open_erp(s: AsyncSession, tenant_id: uuid.UUID) -> ErpConnector | None:
        connection_id = await s.scalar(
            select(Connection.id)
            .where(
                Connection.kind == ConnectionKind.ODOO,
                Connection.status != ConnectionStatus.DISABLED,
            )
            .order_by(Connection.created_at)
            .limit(1)
        )
        if connection_id is None:
            return None
        return await open_erp_connector(s, kms, connection_id, allow_fake=allow_fake)

    return open_erp


class ErpWriter:
    name = "erp-writer"

    def __init__(self, open_erp: OpenErp) -> None:
        self._open_erp = open_erp

    async def handle(self, s: AsyncSession, event: Event) -> None:
        if event.event_type != "ar.payment.applied":
            return
        p = event.payload
        invoice = await s.get(Invoice, uuid.UUID(p["invoice_id"]))
        line = await s.get(BankLine, uuid.UUID(p["bank_line_id"]))
        if invoice is None or line is None:  # pragma: no cover - rows are never deleted
            raise PermanentConnectorError("the payment's invoice or bank line is gone")
        erp = await self._open_erp(s, event.tenant_id)
        if erp is None:
            log.info("no ERP connection: payment not written", extra={"event": str(event.event_id)})
            return
        payment = PaymentDTO(
            invoice_erp_id=invoice.erp_id,
            amount=Decimal(p["amount"]),
            paid_on=dt.date.fromisoformat(p["value_date"]),
            memo=(line.reference_text or "")[:MEMO_CHARS],
        )
        try:
            ref = await erp.register_payment(payment, str(event.event_id))
        except PermanentConnectorError as exc:
            await self._refused(s, event, invoice, payment, str(exc))
            return
        finally:
            await erp.aclose()
        await audit.append(
            s,
            tenant_id=event.tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="erp.payment_registered",
            subject_type="invoice",
            subject_id=invoice.id,
            details={
                "event_id": str(event.event_id),
                "erp_payment_id": ref.erp_id,
                "created": ref.created,  # False: it was already there (a repeat)
                "invoice_number": invoice.number,
                "amount": p["amount"],
            },
        )

    @staticmethod
    async def _refused(
        s: AsyncSession, event: Event, invoice: Invoice, payment: PaymentDTO, why: str
    ) -> None:
        task = ArTask(
            tenant_id=event.tenant_id,
            kind=ArTaskKind.MANUAL_ACTION,
            invoice_id=invoice.id,
            title=f"Register in the ERP by hand: AED {payment.amount:,.2f} on {invoice.number}",
            details={
                "event_id": str(event.event_id),
                "erp_said": why,
                "paid_on": str(payment.paid_on),
            },
            assignee_role=Role.CONTROLLER,
        )
        s.add(task)
        await s.flush()
        await audit.append(
            s,
            tenant_id=event.tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="erp.payment_refused",
            subject_type="invoice",
            subject_id=invoice.id,
            details={"event_id": str(event.event_id), "task_id": str(task.id), "erp_said": why},
        )
        log.warning("the ERP refused a payment", extra={"event": str(event.event_id)})
