"""Register the presenter's own address as a customer contact, for the live Demo 3 (3.10).

    make demo-contact TENANT=rimalcrest CUSTOMER=alnoormedical NAME="Demo Presenter"
    make demo-contact-remove TENANT=rimalcrest CUSTOMER=alnoormedical

**Why it exists:** Demo 3 sends a real email from the presenter's own Gmail account. The
sender gate (3.8, `cashflow.mail.sender`) lets a dispute start work only when its sender is
a known, allowlisted contact of one of the tenant's customers, and the reply goes only to an
allowlisted contact (`cashflow.mail.outbound`). Both read the same table, `contacts`. So the
address is added there, **legitimately**: as an AR team would add a new person at a customer,
not by switching a check off. Nothing else changes; an unregistered address is still blocked.

**The address comes from `DEMO_SENDER_EMAIL` in `.env`** (never the command line), and is
printed and audited only masked (`s***@gmail.com`): it is a real person's address and must
not enter the repo, a shell history, a log line or the audit log in full. The row itself
holds it in full (it has to: the gate compares it), in the tenant's database, under RLS.
`corpus/master_data.json` is never changed: the customer code is only looked up in it.

- **Normalised as the gate normalises** (`normalise_address`: trimmed, lower case), so the
  stored address is exactly what the gate and the send compare.
- **Idempotent:** the same address for the same customer again → `unchanged`, no audit row.
  The address already a contact of *another* customer → refused (the triage would then see
  two customers for one sender and open nothing: `customer_ambiguous`).
- **Audited:** `contact.added` / `contact.removed` (masked address, customer, source).
- **Removal:** the row is deleted, unless an outbound message names it (a sent reply keeps
  its recipient for the audit trail): then it is taken off the allowlist (`is_allowlisted =
  false`), which closes both the gate and the send for it. Only `manual` contacts are ever
  touched: an ERP contact with the same address is refused, never edited.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.audit import log as audit
from cashflow.config import REPO_ROOT, load_settings
from cashflow.db.enums import ActorType, ContactRole, ContactSource
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.customers import Contact, Customer
from cashflow.mail.sender import normalise_address
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants

MASTER_DATA = REPO_ROOT / "corpus" / "master_data.json"
# One @, something on both sides, a dot in the domain, no spaces; at most 254 characters
# (RFC 5321's path limit). The table's own check (`email = lower(email) AND LIKE '%_@_%'`)
# is looser; this one refuses a typo before anything is written.
_ADDRESS = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_ADDRESS = 254
MAX_NAME = 200
VIA = "make demo-contact"


class ContactError(Exception):
    """A refusal: nothing was written."""


@dataclass(frozen=True, slots=True)
class ContactChange:
    # added | updated (back on the allowlist / renamed) | unchanged | deleted |
    # off_allowlist | not_found
    outcome: str
    customer: str
    masked: str
    contact_id: uuid.UUID | None = None


def mask_address(address: str) -> str:
    """`"sam.demo@example.com"` → `"s***@example.com"`: enough to recognise, not to use."""
    local, at, domain = normalise_address(address).partition("@")
    if not at:
        return "***"
    return f"{local[:1]}***@{domain}"


def clean_address(address: str | None) -> str:
    email = normalise_address(address)
    if not email:
        raise ContactError("DEMO_SENDER_EMAIL is empty: put the sending address in .env")
    if len(email) > MAX_ADDRESS or not _ADDRESS.match(email):
        raise ContactError(f"DEMO_SENDER_EMAIL is not an email address ({mask_address(email)})")
    return email


def customer_name(code: str, master: Path = MASTER_DATA) -> str:
    """The customer's name for its corpus code (`alnoormedical` → `Al Noor Medical
    Supplies`). Read only: the master data is never changed."""
    data = json.loads(master.read_text(encoding="utf-8"))
    found = [c["name"] for c in data["customers"] if c["code"] == code.strip().lower()]
    if not found:
        known = ", ".join(sorted(c["code"] for c in data["customers"]))
        raise ContactError(f"no customer with code {code!r} (known: {known})")
    return str(found[0])


async def _customer(s: AsyncSession, name: str) -> Customer:
    rows = list((await s.scalars(select(Customer).where(Customer.name == name))).all())
    if len(rows) != 1:
        raise ContactError(
            f"{len(rows)} customers named {name!r} in this tenant (expected 1): run make demo"
        )
    return rows[0]


async def add_contact(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    customer: str,
    name: str,
    address: str | None,
    role: ContactRole = ContactRole.OTHER,
) -> ContactChange:
    """Put `address` on the tenant's allowlist as a contact of `customer` (its name). 4.1:
    `role` billing or ap makes it the customer's AR contact, so reminders go to it."""
    email = clean_address(address)
    person = " ".join(name.split())[:MAX_NAME]
    if not person:
        raise ContactError('NAME is empty: make demo-contact ... NAME="First Last"')
    masked = mask_address(email)
    async with tenant_transaction(sessions, tenant_id) as s:
        c = await _customer(s, customer)
        rows = list(
            (
                await s.scalars(
                    select(Contact).where(func.lower(Contact.email) == email).with_for_update()
                )
            ).all()
        )
        if any(r.customer_id != c.id for r in rows):
            raise ContactError(
                f"{masked} is already a contact of another customer: remove it there first"
            )
        mine = rows[0] if rows else None
        if mine is not None and mine.source is not ContactSource.MANUAL:
            raise ContactError(f"{masked} is a {mine.source.value} contact: not changed here")
        if mine is not None and mine.is_allowlisted and mine.name == person and mine.role == role:
            return ContactChange("unchanged", c.name, masked, mine.id)
        if mine is None:
            mine = Contact(
                tenant_id=tenant_id,
                customer_id=c.id,
                name=person,
                email=email,
                role=role,
                source=ContactSource.MANUAL,
                is_allowlisted=True,
            )
            s.add(mine)
            outcome = "added"
        else:
            mine.name, mine.is_allowlisted, mine.role = person, True, role
            outcome = "updated"
        await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="contact.added",
            subject_type="contact",
            subject_id=mine.id,
            details={
                "customer_id": str(c.id),
                "email": masked,  # never the full address (a real person's)
                "source": ContactSource.MANUAL.value,
                "outcome": outcome,
                "via": VIA,
            },
        )
        return ContactChange(outcome, c.name, masked, mine.id)


async def remove_contact(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    customer: str,
    address: str | None,
) -> ContactChange:
    """Delete the manual contact, or take it off the allowlist if a message names it."""
    email = clean_address(address)
    masked = mask_address(email)
    async with tenant_transaction(sessions, tenant_id) as s:
        c = await _customer(s, customer)
        mine = await s.scalar(
            select(Contact)
            .where(Contact.customer_id == c.id, func.lower(Contact.email) == email)
            .with_for_update()
        )
        if mine is None:
            return ContactChange("not_found", c.name, masked)
        if mine.source is not ContactSource.MANUAL:
            raise ContactError(f"{masked} is a {mine.source.value} contact: not changed here")
        used = await s.scalar(
            select(func.count())
            .select_from(OutboundMessage)
            .where(OutboundMessage.to_contact_id == mine.id)
        )
        contact_id = mine.id
        if used:
            if not mine.is_allowlisted:
                return ContactChange("unchanged", c.name, masked, contact_id)
            mine.is_allowlisted = False
            outcome = "off_allowlist"
        else:
            await s.delete(mine)
            outcome = "deleted"
        await s.flush()
        await audit.append(
            s,
            tenant_id=tenant_id,
            actor_type=ActorType.SYSTEM,
            actor_id=None,
            action="contact.removed",
            subject_type="contact",
            subject_id=contact_id,
            details={
                "customer_id": str(c.id),
                "email": masked,
                "outcome": outcome,
                "messages": int(used or 0),
                "via": VIA,
            },
        )
        return ContactChange(outcome, c.name, masked, contact_id)


# ------------------------------------------------------------------ the command
async def main_async(
    step: str, slug: str, code: str, name: str, role: ContactRole = ContactRole.OTHER
) -> int:
    settings = load_settings()
    address = settings.demo_sender_email.get_secret_value() if settings.demo_sender_email else None
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}: run make demo-live first")
            return 2
        try:
            customer = customer_name(code)
            if step == "add":
                done = await add_contact(sessions, tenant.tenant_id, customer, name, address, role)
            else:
                done = await remove_contact(sessions, tenant.tenant_id, customer, address)
        except ContactError as exc:
            print(f"refused, nothing changed: {exc}")
            return 2
        print(f"{done.masked} for {done.customer}: {done.outcome}")
        if step == "add":
            print("  the sender gate and the reply allowlist now accept this address")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Demo 3: the presenter's address as a contact")
    parser.add_argument("step", choices=("add", "remove"))
    parser.add_argument("--tenant", default="rimalcrest")
    parser.add_argument("--customer", required=True, help="the corpus code, e.g. alnoormedical")
    parser.add_argument("--name", default="", help="the contact's display name (add)")
    parser.add_argument(
        "--role",
        choices=("other", "billing", "ap"),
        default="other",
        help="4.1: billing or ap = the customer's AR contact (collection reminders go to it)",
    )
    args = parser.parse_args()
    if args.step == "add" and not args.name.strip():
        print('refused: NAME is empty (make demo-contact ... NAME="First Last")')
        return 2
    return asyncio.run(
        main_async(args.step, args.tenant, args.customer, args.name, ContactRole(args.role))
    )


if __name__ == "__main__":
    sys.exit(main())
