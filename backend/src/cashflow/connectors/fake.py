"""An in-memory ERP built from the demo corpus: the same customers and 100 invoices the
seeding script loads into Odoo (corpus/master_data.json, corpus/odoo_seeds/invoices.json).

It passes the same contract tests as the real Odoo connector, so the sync (and CI, which
has no Odoo) can run against it. It behaves like an ERP where it matters: incremental reads
"at or after" a time, ordered by change time, and idempotent payments and credit notes by
`ref`. A credit note lowers what the invoice still owes (as Odoo does once the credit note
is reconciled with the invoice): fully credited → `credited`, partly → `partially_paid`.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import TypeVar

from cashflow.config import REPO_ROOT
from cashflow.connectors.base import (
    ConnectionCheck,
    ContactDTO,
    CreditNoteDTO,
    CustomerDTO,
    ErpRef,
    InvoiceDTO,
    InvoiceLineDTO,
    PaymentDTO,
    PermanentConnectorError,
)
from cashflow.db.enums import InvoiceStatus, Language

CORPUS = REPO_ROOT / "corpus"
CENT = Decimal("0.01")
T = TypeVar("T", CustomerDTO, InvoiceDTO)


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


class FakeErpConnector:
    def __init__(self, corpus: Path = CORPUS, clock: Callable[[], dt.datetime] = _utc_now) -> None:
        self._clock = clock
        master = json.loads((corpus / "master_data.json").read_text(encoding="utf-8"))
        rows = json.loads((corpus / "odoo_seeds" / "invoices.json").read_text(encoding="utf-8"))
        loaded = clock()
        contacts: dict[str, list[ContactDTO]] = {}
        for n, person in enumerate(master["contacts"], start=1):
            contacts.setdefault(person["customer_code"], []).append(
                ContactDTO(
                    erp_id=f"contact-{n}",
                    name=person["name"],
                    email=person["email"].lower(),
                    title=person["title"],
                    phone=person["phone"],
                )
            )
        self._customer_id = {c["code"]: f"customer-{c['erp_id']}" for c in master["customers"]}
        self.customers: dict[str, CustomerDTO] = {}
        for c in master["customers"]:
            dto = CustomerDTO(
                erp_id=self._customer_id[c["code"]],
                name=c["name"],
                trn=c["trn"],
                parent_erp_id=self._customer_id.get(c["parent_code"] or ""),
                payment_terms_days=c["payment_terms_days"],
                preferred_language=Language(c["preferred_language"]),
                updated_at=loaded,
                contacts=tuple(contacts.get(c["code"], [])),
                code=c["code"],
            )
            self.customers[dto.erp_id] = dto
        self.invoices: dict[str, InvoiceDTO] = {}
        for n, inv in enumerate(rows, start=1):
            total = Decimal(str(inv["amount_aed"])).quantize(CENT)
            paid = inv["status_label"] == "paid"
            lines = tuple(
                InvoiceLineDTO(
                    line_no=i,
                    description=line["description"],
                    quantity=Decimal(str(line["quantity"])).quantize(Decimal("0.001")),
                    unit_price=Decimal(str(line["unit_price_aed"])).quantize(CENT),
                    vat_rate=Decimal("0.0000"),
                    line_total=(
                        Decimal(str(line["quantity"])) * Decimal(str(line["unit_price_aed"]))
                    ).quantize(CENT),
                )
                for i, line in enumerate(inv["line_items"], start=1)
            )
            invoice = InvoiceDTO(
                erp_id=f"invoice-{n}",
                number=inv["invoice_number"],
                customer_erp_id=self._customer_id[inv["customer_code"]],
                issue_date=dt.date.fromisoformat(inv["issued_date"]),
                due_date=dt.date.fromisoformat(inv["due_date"]),
                currency=inv["currency"],
                total_amount=total,
                open_amount=Decimal("0.00") if paid else total,
                status=InvoiceStatus.PAID if paid else InvoiceStatus.OPEN,
                updated_at=loaded,
                lines=lines,
            )
            self.invoices[invoice.erp_id] = invoice
        self._payments: dict[str, str] = {}  # ref -> payment id
        self.credit_notes: dict[str, ErpRef] = {}  # ref -> the credit note
        self.credit_note_calls = 0  # create_credit_note calls, repeats included (tests)

    async def aclose(self) -> None:
        return None

    async def check(self) -> ConnectionCheck:
        return ConnectionCheck(ok=True, detail="fake ERP (demo corpus)")

    @staticmethod
    def _since(items: list[T], since: dt.datetime | None) -> list[T]:
        chosen = [i for i in items if since is None or i.updated_at >= since]
        return sorted(chosen, key=lambda i: (i.updated_at, i.erp_id))

    async def fetch_customers(self, since: dt.datetime | None) -> AsyncIterator[CustomerDTO]:
        for c in self._since(list(self.customers.values()), since):
            yield c

    async def fetch_invoices(self, since: dt.datetime | None) -> AsyncIterator[InvoiceDTO]:
        for i in self._since(list(self.invoices.values()), since):
            yield i

    async def register_payment(self, payment: PaymentDTO, ref: str) -> ErpRef:
        if ref in self._payments:
            return ErpRef(erp_id=self._payments[ref], created=False)
        invoice = self.invoices.get(payment.invoice_erp_id)
        if invoice is None or invoice.status in (InvoiceStatus.PAID, InvoiceStatus.CANCELLED):
            raise PermanentConnectorError(
                f"invoice {payment.invoice_erp_id} is not open for payment"
            )
        if payment.amount > invoice.open_amount:
            raise PermanentConnectorError(
                f"payment {payment.amount} is more than invoice {invoice.erp_id} still owes"
            )
        left = invoice.open_amount - payment.amount
        self.invoices[invoice.erp_id] = replace(
            invoice,
            open_amount=left,
            status=InvoiceStatus.PAID if left == 0 else InvoiceStatus.PARTIALLY_PAID,
            updated_at=self._clock(),
        )
        self._payments[ref] = f"payment-{len(self._payments) + 1}"
        return ErpRef(erp_id=self._payments[ref], created=True)

    async def create_credit_note(self, credit: CreditNoteDTO, ref: str) -> ErpRef:
        self.credit_note_calls += 1
        if ref in self.credit_notes:
            return replace(self.credit_notes[ref], created=False)
        invoice = self.invoices.get(credit.invoice_erp_id)
        if invoice is None or invoice.status not in (
            InvoiceStatus.OPEN,
            InvoiceStatus.PARTIALLY_PAID,
        ):
            raise PermanentConnectorError(
                f"invoice {credit.invoice_erp_id} is not open for a credit note"
            )
        if credit.amount <= 0 or credit.amount > invoice.open_amount:
            raise PermanentConnectorError(
                f"credit {credit.amount} is more than invoice {invoice.erp_id} still owes"
            )
        left = invoice.open_amount - credit.amount
        self.invoices[invoice.erp_id] = replace(
            invoice,
            open_amount=left,
            status=InvoiceStatus.CREDITED if left == 0 else InvoiceStatus.PARTIALLY_PAID,
            updated_at=self._clock(),
        )
        n = len(self.credit_notes) + 1
        done = ErpRef(erp_id=f"credit-note-{n}", created=True, number=f"RINV/2026/{n:05d}")
        self.credit_notes[ref] = done
        return done
