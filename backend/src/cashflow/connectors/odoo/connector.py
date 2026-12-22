"""The Odoo 19 ERP connector (JSON-2), mapping Odoo records to our DTOs.

Incremental reads, and why they work this way: Odoo stores `write_date` with microseconds
but the API shows whole seconds. Paging by "after the last (write_date, id) I saw" would
compare against a cut-off value and could skip or repeat forever. Instead each fetch:
1. asks for the matching **ids** only, ordered by write_date (a small, fast query, and a
   snapshot: a record changed after it simply shows up in the next sync);
2. reads those ids in chunks of `page_size`.
The caller keeps the newest `updated_at` as its cursor and asks "at or after" it next time,
so rows from that same second come again (harmless: the sync upserts) and none are missed.
Customers (P2-18): an incremental read also brings the customer companies whose **contacts**
changed since (a contact created on its own does not touch the company's `write_date`),
each once, dated by its newest change so the cursor only moves forward.

Odoo → our model:
- customers: companies with `customer_rank > 0`; contacts = their child partners with an
  e-mail, **plus the company's own e-mail** (P2-18: a new company often has no child
  contact, only an address on the company record; without it the customer's first dispute
  was held by the sender gate as "unknown sender"); one contact per address, a child first;
  payment terms → days (see `_terms_days`);
- invoices: posted or cancelled `out_invoice`s; `amount_residual` → open amount;
  `payment_state` → our status (`in_payment` counts as paid: the money is registered,
  only the bank reconciliation is pending).
- credit notes (3.7): a posted `out_refund` with `reversed_entry_id` = the invoice and
  `ref` = the dispute's number, reconciled with the invoice's receivable line so the
  invoice's `amount_residual` drops by the credit (what the next sync reads back).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator, Sequence
from decimal import Decimal
from typing import Any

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
from cashflow.connectors.odoo.client import OdooClient
from cashflow.db.enums import InvoiceStatus, Language

PAGE_SIZE = 200
ODOO_TIME = "%Y-%m-%d %H:%M:%S"  # UTC, no time zone (Odoo's format)
CENT = Decimal("0.01")

_STATUS = {
    "not_paid": InvoiceStatus.OPEN,
    "partial": InvoiceStatus.PARTIALLY_PAID,
    "in_payment": InvoiceStatus.PAID,
    "paid": InvoiceStatus.PAID,
    "reversed": InvoiceStatus.CREDITED,
}
_CUSTOMER_FIELDS = [
    "name",
    "ref",
    "vat",
    "parent_id",
    "lang",
    "write_date",
    "property_payment_term_id",
    "child_ids",
    "email",
]
_INVOICE_FIELDS = [
    "name",
    "commercial_partner_id",
    "invoice_date",
    "invoice_date_due",
    "currency_id",
    "amount_total",
    "amount_residual",
    "payment_state",
    "state",
    "write_date",
    "invoice_line_ids",
]


def _money(value: float) -> Decimal:
    """JSON numbers arrive as floats; round once, to cents, as Odoo itself does."""
    return Decimal(str(value)).quantize(CENT)


def _utc(value: str) -> dt.datetime:
    return dt.datetime.strptime(value, ODOO_TIME).replace(tzinfo=dt.UTC)


def _odoo_time(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).strftime(ODOO_TIME)


def _id(many2one: Any) -> int | None:
    """Odoo sends a many2one as [id, "display name"], or false when empty."""
    return int(many2one[0]) if many2one else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _email(value: Any) -> str | None:
    """`" Hana.AlBlooshi@Example.AE "` → `"hana.alblooshi@example.ae"`; Odoo's false → None."""
    return e.strip().lower() if (e := _text(value)) else None


def with_company_email(
    partner_id: int, name: str, email: Any, children: tuple[ContactDTO, ...]
) -> tuple[ContactDTO, ...]:
    """The child contacts, then the company's own address as one more contact (P2-18), unless
    it is empty or a child already has it (one contact per address: the child's name and
    title are the better record). Its `erp_id` is the company's own partner id: children are
    other `res.partner` records, so their ids differ (and `contacts` is keyed by customer +
    address, not by this id: `sync/erp.py`)."""
    address = _email(email)
    if address is None or any(c.email == address for c in children):
        return children
    return (*children, ContactDTO(str(partner_id), name, address, None, None))


class OdooConnector:
    def __init__(self, client: OdooClient, *, page_size: int = PAGE_SIZE) -> None:
        self._odoo = client
        self._page = page_size

    @classmethod
    def connect(cls, url: str, database: str, api_key: str) -> OdooConnector:
        return cls(OdooClient(url, database, api_key))

    async def aclose(self) -> None:
        await self._odoo.aclose()

    # ------------------------------------------------------------------ check
    async def check(self) -> ConnectionCheck:
        uid = (await self._odoo.call("res.users", "context_get"))["uid"]
        (me,) = await self._odoo.search_read("res.users", [["id", "=", uid]], ["login"])
        return ConnectionCheck(ok=True, detail=f"Odoo JSON-2, user {me['login']}")

    # ------------------------------------------------------------------ reading
    async def _changed(
        self, model: str, domain: list[Any], fields: list[str], since: dt.datetime | None
    ) -> AsyncIterator[dict[str, Any]]:
        if since is not None:
            domain = [*domain, ["write_date", ">=", _odoo_time(since)]]
        ids: list[int] = await self._odoo.call(
            model, "search", domain=domain, order="write_date asc, id asc"
        )
        async for row in self._read_in_order(model, ids, fields):
            yield row

    async def _read_in_order(
        self, model: str, ids: Sequence[int], fields: list[str]
    ) -> AsyncIterator[dict[str, Any]]:
        for start in range(0, len(ids), self._page):
            chunk = ids[start : start + self._page]
            rows = await self._odoo.search_read(model, [["id", "in", list(chunk)]], fields)
            by_id = {r["id"]: r for r in rows}
            for record_id in chunk:  # keep the order of the snapshot
                if record_id in by_id:  # deleted since the snapshot: gone, skip it
                    yield by_id[record_id]

    async def _customers_changed(
        self, domain: list[Any], since: dt.datetime
    ) -> tuple[list[int], dict[int, dt.datetime]]:
        """The customer ids to read after `since`, oldest change first, and when each changed.

        A company changes when its own record does **or when one of its contacts does**
        (P2-18): a contact created or edited on its own, not from the company's form, leaves
        the company's `write_date` alone, so the sync would never see it. Such a company's
        change time is its newest contact's `write_date` (later than its own), so the
        caller's cursor (the last record's time) still only moves forward. Both reads are
        small (ids, dates); the records are then read in pages as before."""
        after = ["write_date", ">=", _odoo_time(since)]
        own = await self._odoo.search_read(
            "res.partner", [*domain, after], ["write_date"], order="write_date asc, id asc"
        )
        changed = {int(r["id"]): _utc(r["write_date"]) for r in own}
        children = await self._odoo.search_read(
            "res.partner",
            [["parent_id", "!=", False], ["type", "=", "contact"], after],
            ["parent_id", "commercial_partner_id", "write_date"],
        )
        via_contact: dict[int, dt.datetime] = {}
        for c in children:
            company = _id(c.get("commercial_partner_id")) or _id(c["parent_id"])
            if company is not None:
                at = _utc(c["write_date"])
                via_contact[company] = max(at, via_contact.get(company, at))
        if via_contact:  # only customer companies (the same domain), whatever their own date
            found = await self._odoo.search_read(
                "res.partner", [*domain, ["id", "in", sorted(via_contact)]], ["write_date"]
            )
            for r in found:
                company, own_at = int(r["id"]), _utc(r["write_date"])
                changed[company] = max(changed.get(company, own_at), via_contact[company])
        ids = sorted(changed, key=lambda i: (changed[i], i))
        return ids, changed

    async def fetch_customers(self, since: dt.datetime | None) -> AsyncIterator[CustomerDTO]:
        domain = [["is_company", "=", True], ["customer_rank", ">", 0]]
        terms: dict[int, int] = {}
        changed_at: dict[int, dt.datetime] = {}
        if since is None:  # the first sync: every customer, as it always was
            rows = self._changed("res.partner", domain, _CUSTOMER_FIELDS, None)
        else:
            ids, changed_at = await self._customers_changed(domain, since)
            rows = self._read_in_order("res.partner", ids, _CUSTOMER_FIELDS)
        async for p in rows:
            own_at = _utc(p["write_date"])
            term_id = _id(p["property_payment_term_id"])
            if term_id is not None and term_id not in terms:
                terms[term_id] = await self._terms_days(term_id)
            yield CustomerDTO(
                erp_id=str(p["id"]),
                name=p["name"],
                trn=_text(p["vat"]),
                parent_erp_id=str(pid) if (pid := _id(p["parent_id"])) else None,
                payment_terms_days=terms.get(term_id, 0) if term_id else 0,
                preferred_language=Language.AR if str(p["lang"]).startswith("ar") else Language.EN,
                updated_at=max(own_at, changed_at.get(p["id"], own_at)),
                contacts=with_company_email(
                    p["id"], p["name"], p.get("email"), await self._contacts(p["child_ids"])
                ),
                code=_text(p.get("ref")),
            )

    async def _contacts(self, child_ids: Sequence[int]) -> tuple[ContactDTO, ...]:
        if not child_ids:
            return ()
        rows = await self._odoo.search_read(
            "res.partner",
            [["id", "in", list(child_ids)], ["type", "=", "contact"]],
            ["name", "email", "function", "phone"],
        )
        return tuple(
            ContactDTO(
                erp_id=str(r["id"]),
                name=r["name"],
                email=_email(r["email"]),
                title=_text(r["function"]),
                phone=_text(r["phone"]),
            )
            for r in sorted(rows, key=lambda r: r["id"])
        )

    async def _terms_days(self, term_id: int) -> int:
        """A payment term as one number of days. "N days after the invoice" is exact; a
        month-end rule ("end of following month") is counted as N + 30 days, close enough
        for ageing and reminders. The invoice's own due date is always exact."""
        lines = await self._odoo.search_read(
            "account.payment.term.line", [["payment_id", "=", term_id]], ["nb_days", "delay_type"]
        )
        days = [int(x["nb_days"]) + (0 if x["delay_type"] == "days_after" else 30) for x in lines]
        return min(max(days, default=0), 365)

    async def fetch_invoices(self, since: dt.datetime | None) -> AsyncIterator[InvoiceDTO]:
        domain = [["move_type", "=", "out_invoice"], ["state", "in", ["posted", "cancel"]]]
        async for m in self._changed("account.move", domain, _INVOICE_FIELDS, since):
            total, residual = _money(m["amount_total"]), _money(m["amount_residual"])
            status = (
                InvoiceStatus.CANCELLED
                if m["state"] == "cancel"
                else _STATUS.get(m["payment_state"], InvoiceStatus.OPEN)
            )
            yield InvoiceDTO(
                erp_id=str(m["id"]),
                number=m["name"],
                customer_erp_id=str(_id(m["commercial_partner_id"])),
                issue_date=dt.date.fromisoformat(m["invoice_date"]),
                due_date=dt.date.fromisoformat(m["invoice_date_due"] or m["invoice_date"]),
                currency=m["currency_id"][1],
                total_amount=total,
                open_amount=Decimal("0.00") if status is InvoiceStatus.PAID else residual,
                status=status,
                updated_at=_utc(m["write_date"]),
                lines=await self._lines(m["invoice_line_ids"]),
            )

    async def _lines(self, line_ids: Sequence[int]) -> tuple[InvoiceLineDTO, ...]:
        if not line_ids:
            return ()
        rows = await self._odoo.search_read(
            "account.move.line",
            [["id", "in", list(line_ids)], ["display_type", "=", "product"]],
            ["name", "quantity", "price_unit", "price_subtotal", "price_total", "sequence"],
        )
        rows.sort(key=lambda r: (r["sequence"], r["id"]))
        out = []
        for no, r in enumerate(rows, start=1):
            subtotal, line_total = _money(r["price_subtotal"]), _money(r["price_total"])
            vat = (
                ((line_total - subtotal) / subtotal).quantize(Decimal("0.0001"))
                if subtotal
                else Decimal(0)
            )
            out.append(
                InvoiceLineDTO(
                    line_no=no,
                    description=r["name"] or "",
                    quantity=Decimal(str(r["quantity"])).quantize(Decimal("0.001")),
                    unit_price=_money(r["price_unit"]),
                    vat_rate=vat,
                    line_total=line_total,
                )
            )
        return tuple(out)

    # ------------------------------------------------------------------ writing
    async def register_payment(self, payment: PaymentDTO, ref: str) -> ErpRef:
        """One payment on one invoice. `ref` (our event id) goes into the payment's memo;
        if a payment with that memo exists, nothing new is written (a retry is safe).

        Odoo runs each call in its own transaction, so "look up, then create" is two calls:
        two workers with the same ref at the same instant could both create. Our side makes
        that impossible: one workflow per bank line (Temporal) and one ref per allocation."""
        existing = await self._odoo.search_read(
            "account.payment", [["memo", "=", ref]], ["id"], limit=1
        )
        if existing:
            return ErpRef(erp_id=str(existing[0]["id"]), created=False)
        invoice_id = int(payment.invoice_erp_id)
        found = await self._odoo.search_read(
            "account.move", [["id", "=", invoice_id]], ["state", "amount_residual"]
        )
        invoice = found[0] if found else None
        if invoice is None or invoice["state"] != "posted":
            raise PermanentConnectorError(f"Odoo invoice {invoice_id} is not open for payment")
        if payment.amount > _money(invoice["amount_residual"]):
            raise PermanentConnectorError(
                f"payment {payment.amount} is more than invoice {invoice_id} still owes"
            )
        context = {"active_model": "account.move", "active_ids": [invoice_id]}
        (wizard,) = await self._odoo.call(
            "account.payment.register",
            "create",
            vals_list=[
                {
                    "amount": float(payment.amount),
                    "payment_date": payment.paid_on.isoformat(),
                    "communication": ref,
                }
            ],
            context=context,
        )
        action = await self._odoo.call(
            "account.payment.register", "action_create_payments", ids=[wizard], context=context
        )
        return ErpRef(erp_id=str(action.get("res_id", "")), created=True)

    async def create_credit_note(self, credit: CreditNoteDTO, ref: str) -> ErpRef:
        """A credit note (Odoo: `account.move` of type `out_refund`) for part or all of what
        the invoice still owes. `ref` (the dispute's number) goes into the move's `ref`; a
        non-cancelled refund with that ref already there → it is returned, nothing new is
        written (a retry is safe). As with payments, "look up, then create" is two calls;
        one `CreditNoteSaga` per dispute (Temporal) means one writer per ref.

        Steps: check the invoice (posted customer invoice, the credit ≤ `amount_residual`,
        else `PermanentConnectorError` before anything is written) → create the refund with
        one line (the reason, quantity 1, the amount, no taxes: the amount is already
        VAT-inclusive, as our invoice amounts) → `action_post` → reconcile the refund's and
        the invoice's open receivable lines → read the posted number back. A failure after
        the create leaves a refund that the next call finds by its ref: it is never
        created twice, and never reversed by us."""
        existing = await self._odoo.search_read(
            "account.move",
            [["move_type", "=", "out_refund"], ["ref", "=", ref], ["state", "!=", "cancel"]],
            ["id", "name", "state"],
            limit=1,
        )
        if existing:
            found = existing[0]
            if found["state"] == "draft":  # created, the post failed: finish it
                await self._post_and_reconcile(int(found["id"]), int(credit.invoice_erp_id))
                found = (
                    await self._odoo.search_read(
                        "account.move", [["id", "=", found["id"]]], ["id", "name"]
                    )
                )[0]
            return ErpRef(erp_id=str(found["id"]), created=False, number=_text(found["name"]))
        invoice_id = int(credit.invoice_erp_id)
        rows = await self._odoo.search_read(
            "account.move",
            [["id", "=", invoice_id]],
            ["state", "move_type", "amount_residual", "partner_id", "currency_id"],
        )
        invoice = rows[0] if rows else None
        if invoice is None or invoice["state"] != "posted" or invoice["move_type"] != "out_invoice":
            raise PermanentConnectorError(
                f"Odoo invoice {invoice_id} is not open for a credit note"
            )
        if credit.amount <= 0 or credit.amount > _money(invoice["amount_residual"]):
            raise PermanentConnectorError(
                f"credit {credit.amount} is more than invoice {invoice_id} still owes"
            )
        (refund_id,) = await self._odoo.call(
            "account.move",
            "create",
            vals_list=[
                {
                    "move_type": "out_refund",
                    "partner_id": _id(invoice["partner_id"]),
                    "currency_id": _id(invoice["currency_id"]),
                    "reversed_entry_id": invoice_id,
                    "ref": ref,
                    "invoice_line_ids": [
                        [
                            0,
                            0,
                            {
                                "name": credit.reason,
                                "quantity": 1,
                                "price_unit": float(credit.amount),
                                "tax_ids": [[6, 0, []]],
                            },
                        ]
                    ],
                }
            ],
        )
        await self._post_and_reconcile(int(refund_id), invoice_id)
        (posted,) = await self._odoo.search_read(
            "account.move", [["id", "=", refund_id]], ["id", "name"]
        )
        return ErpRef(erp_id=str(refund_id), created=True, number=_text(posted["name"]))

    async def _post_and_reconcile(self, refund_id: int, invoice_id: int) -> None:
        await self._odoo.call("account.move", "action_post", ids=[refund_id])
        lines = await self._odoo.search_read(
            "account.move.line",
            [
                ["move_id", "in", [refund_id, invoice_id]],
                ["account_type", "=", "asset_receivable"],
                ["reconciled", "=", False],
            ],
            ["id"],
        )
        if len(lines) >= 2:
            await self._odoo.call("account.move.line", "reconcile", ids=[x["id"] for x in lines])
