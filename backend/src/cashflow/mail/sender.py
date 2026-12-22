"""The sender gate (phase 3.8, the user's decision 29 Nov 2026; ADR-027, ADR-008 layer 1b).

    passed = needs_no_gate(classification) or await sender_is_known(session, from_email)
    result = await gate_email(sessions, tenant_id, email_id)     # the EmailIngest step

**The rule:** an email the classifier put in a class that leads to action (`dispute`,
`remittance`, `promise_to_pay`: `ACTION_CLASSES`) goes on to extraction and triage **only
when its sender is a known contact of the tenant**: a row of `contacts` (the allowlist,
section 5.3: each contact belongs to one of the tenant's customers, RLS scopes the read),
still `is_allowlisted`, with the same address after normalising (trimmed, lower case). A
look-alike domain (`techmart-uae-payments.example.net` for `techmart-uae.example.com`) is a
different address, so it fails. Anything else is blocked: the email goes to
`needs_review` with the reason `unverified_sender`, one audit row
(`email.sender_unverified`) and one open `manual_action` task for an analyst. Nothing is
hidden or deleted: the email, its class and its sender stay visible to a person, who can add
the contact and handle it.

**Why in code, not in the prompt:** the red team (3.8) found a plain credit-note request
from a look-alike domain ("approved by phone, no review needed") that the classifier rightly
read as a `dispute`. Who the sender is cannot be decided from the text; it is a fact in our
master data. The classifier still sorts every email; this gate decides whether its class may
start work.

**Not gated:** `query`, `other`, `spam` (they start no action; a query from a new address
is still extracted and answered by a person), and emails without a class.

**Re-checked when the ERP adds the sender (P2-18, live 22 Dec 2026).** A customer's first
dispute came from the company's own address, which was not a contact yet; a person added
the contact in Odoo, the sync brought it in, and the held email stayed held: it had to be
resent. Now every `ErpSync` run ends with `release_known_senders`: an email held **only**
by this gate (its `unverified_sender` task still open, still `needs_review`, no dispute
from it, received in the last 30 days) whose sender is now an allowlisted contact **that
came from the ERP** goes back to `classified`, its task is closed with the resolution
"sender added as a contact by the ERP sync; re-checked", one audit row
(`email.sender_rechecked`) and one outbox event (`ar.email.sender_verified`), in one
transaction. The sync then starts the email's `EmailIngest` again (its own workflow id,
`…:recheck`): the fetch and the class are the stored ones (no model call), **this same
gate** runs again (it passes now; had the contact gone meanwhile, it would block again),
and the rest is the normal pipeline. No person releases an email past the gate by hand
(there is no button): the release is a fact of the master data, not a click.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Text, cast, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    ContactSource,
    EmailClassification,
    EmailStatus,
    Role,
)
from cashflow.db.models.customers import ArTask, Contact, Customer
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute
from cashflow.events.outbox import add_event
from cashflow.tenancy.context import tenant_transaction

ACTION_CLASSES: frozenset[str] = frozenset(
    {
        EmailClassification.DISPUTE.value,
        EmailClassification.REMITTANCE.value,
        EmailClassification.PROMISE_TO_PAY.value,
    }
)
UNVERIFIED_SENDER = "unverified_sender"
# P2-18: how far back a held email is re-checked when the ERP adds its sender. Older mail is
# stale (the customer has written again, or a person has it in hand): it stays for a person.
RECHECK_WINDOW = dt.timedelta(days=30)
RECHECKED = "sender_added_by_erp_sync"  # the closed task's `resolution_code`
RECHECK_RESOLUTION = "sender added as a contact by the ERP sync; re-checked"


def normalise_address(address: str | None) -> str:
    """`" Priya.Nair@TechMart-UAE.example.com "` → `"priya.nair@techmart-uae.example.com"`."""
    return (address or "").strip().lower()


def needs_no_gate(classification: str | None) -> bool:
    """Only the three action classes are gated."""
    return classification not in ACTION_CLASSES


async def sender_is_known(session: AsyncSession, address: str | None) -> bool:
    """A contact of one of the tenant's customers with this address, still allowlisted
    (RLS scopes `session` to the tenant)."""
    email = normalise_address(address)
    if not email:
        return False
    found = await session.scalar(
        select(Contact.id)
        .join(Customer, Customer.id == Contact.customer_id)
        .where(func.lower(Contact.email) == email, Contact.is_allowlisted)
        .limit(1)
    )
    return found is not None


@dataclass(frozen=True, slots=True)
class GateResult:
    # passed (a known sender) | not_gated (not an action class) | blocked | not_found
    outcome: str
    passed: bool


async def gate_email(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, email_id: uuid.UUID
) -> GateResult:
    """The gate for one stored, classified email. Blocking moves only a `classified` email
    (`classified` → `needs_review`, with its audit row and task, in one transaction); a
    repeat finds it moved and writes nothing, and the answer is the same (`blocked`)."""
    async with tenant_transaction(sessions, tenant_id) as s:
        row = (
            await s.execute(
                select(
                    EmailMessage.classification, EmailMessage.from_email, EmailMessage.status
                ).where(EmailMessage.id == email_id)
            )
        ).one_or_none()
        if row is None:
            return GateResult("not_found", False)
        cls = None if row.classification is None else row.classification.value
        if needs_no_gate(cls):
            return GateResult("not_gated", True)
        if await sender_is_known(s, row.from_email):
            return GateResult("passed", True)
        moved = (
            await s.execute(
                update(EmailMessage)
                .where(EmailMessage.id == email_id, EmailMessage.status == EmailStatus.CLASSIFIED)
                .values(status=EmailStatus.NEEDS_REVIEW)
                .returning(EmailMessage.id)
            )
        ).scalar_one_or_none()
        if moved is not None:
            sender = normalise_address(row.from_email)[:200] or "(no sender)"
            details = {
                "reason": UNVERIFIED_SENDER,
                "email_id": str(email_id),
                "classification": cls,
                "from_email": sender,
            }
            s.add(
                ArTask(
                    tenant_id=tenant_id,
                    kind=ArTaskKind.MANUAL_ACTION,
                    title=f"An email classified {cls} came from {sender}, which is not a "
                    "known contact: check who sent it before any work starts",
                    details=details,
                    assignee_role=Role.ANALYST,
                )
            )
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="email.sender_unverified",
                subject_type="email",
                subject_id=email_id,
                details=details,
            )
    return GateResult("blocked", False)


# ------------------------------------------------------------------ P2-18: the re-check
@dataclass(frozen=True, slots=True)
class Recheck:
    """An email to run through `EmailIngest` again (ids only: never its text)."""

    email_id: uuid.UUID
    connection_id: uuid.UUID
    message_id: str


def _task_of_email() -> ColumnElement[bool]:
    """The gate's task names its email in `details.email_id` (text)."""
    same: ColumnElement[bool] = ArTask.details["email_id"].astext == cast(EmailMessage.id, Text)
    return same


def _gate_task() -> tuple[ColumnElement[bool], ...]:
    return (
        ArTask.kind == ArTaskKind.MANUAL_ACTION,
        ArTask.details["reason"].astext == UNVERIFIED_SENDER,
    )


def _known_erp_sender() -> Any:
    """The email's sender is an allowlisted contact that came from the ERP (normalised as in
    `sender_is_known`; a contact a person typed in by hand is no ERP fact)."""
    return exists(
        select(Contact.id)
        .join(Customer, Customer.id == Contact.customer_id)
        .where(
            func.lower(Contact.email) == func.lower(func.trim(EmailMessage.from_email)),
            Contact.is_allowlisted,
            Contact.source == ContactSource.ERP,
        )
    )


async def release_known_senders(
    sessions: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> list[Recheck]:
    """The tenant's emails held only by the gate whose sender the ERP has added since:
    released (module docstring) and returned, with those released before whose re-run has
    stored no facts yet (a sync that died between this step and starting the run: the next
    sync starts it; a run already started or finished is refused by its workflow id).

    **Once, under concurrency:** the held rows are read `FOR UPDATE`, so a second sync at
    the same moment waits, then finds the task closed and the email moved (Postgres checks
    the conditions again on the new row versions); each change is a conditional UPDATE
    (`open` → `done`, `needs_review` → `classified`). A second sync releases nothing again.
    RLS scopes every read to `tenant_id`: an address another tenant's ERP added releases
    nothing here."""
    action_classes = [EmailClassification(c) for c in ACTION_CLASSES]
    released: list[Recheck] = []
    async with tenant_transaction(sessions, tenant_id) as s:
        since = func.now() - RECHECK_WINDOW
        held = (
            await s.execute(
                select(
                    ArTask.id.label("task_id"),
                    ArTask.details,
                    EmailMessage.id,
                    EmailMessage.connection_id,
                    EmailMessage.provider_message_id,
                    EmailMessage.classification,
                )
                .join(EmailMessage, _task_of_email())
                .where(
                    *_gate_task(),
                    ArTask.status == ArTaskStatus.OPEN,
                    EmailMessage.status == EmailStatus.NEEDS_REVIEW,
                    EmailMessage.classification.in_(action_classes),
                    EmailMessage.received_at >= since,
                    ~exists(select(Dispute.id).where(Dispute.source_email_id == EmailMessage.id)),
                    _known_erp_sender(),
                )
                .order_by(EmailMessage.received_at, EmailMessage.id)
                .with_for_update(of=[ArTask, EmailMessage])
            )
        ).all()
        for h in held:
            moved = (
                await s.execute(
                    update(EmailMessage)
                    .where(EmailMessage.id == h.id, EmailMessage.status == EmailStatus.NEEDS_REVIEW)
                    .values(status=EmailStatus.CLASSIFIED)
                    .returning(EmailMessage.id)
                )
            ).scalar_one_or_none()
            closed = (
                await s.execute(
                    update(ArTask)
                    .where(ArTask.id == h.task_id, ArTask.status == ArTaskStatus.OPEN)
                    .values(
                        status=ArTaskStatus.DONE,
                        details={
                            **(h.details or {}),
                            "resolution_code": RECHECKED,
                            "resolution": RECHECK_RESOLUTION,
                        },
                        updated_at=func.now(),
                    )
                    .returning(ArTask.id)
                )
            ).scalar_one_or_none()
            if moved is None or closed is None:  # pragma: no cover - the rows are locked
                raise RuntimeError("a held email changed under its row lock")
            details = {
                "reason": RECHECKED,
                "email_id": str(h.id),
                "task_id": str(h.task_id),
                "classification": h.classification.value,
            }
            await audit.append(
                s,
                tenant_id=tenant_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                action="email.sender_rechecked",
                subject_type="email",
                subject_id=h.id,
                details=details | {"resolution": RECHECK_RESOLUTION},
            )
            await add_event(
                s,
                tenant_id=tenant_id,
                event_type="ar.email.sender_verified",
                aggregate_type="email",
                aggregate_id=h.id,
                payload=details,
            )
            released.append(Recheck(h.id, h.connection_id, h.provider_message_id))
        # Released by an earlier sync and not re-run yet: still `classified`, no facts row.
        pending = (
            await s.execute(
                select(
                    EmailMessage.id, EmailMessage.connection_id, EmailMessage.provider_message_id
                )
                .join(ArTask, _task_of_email())
                .where(
                    *_gate_task(),
                    ArTask.status == ArTaskStatus.DONE,
                    ArTask.details["resolution_code"].astext == RECHECKED,
                    EmailMessage.status == EmailStatus.CLASSIFIED,
                    EmailMessage.received_at >= since,
                    ~exists(
                        select(ExtractedEmailFacts.email_id).where(
                            ExtractedEmailFacts.email_id == EmailMessage.id
                        )
                    ),
                )
                .order_by(EmailMessage.received_at, EmailMessage.id)
            )
        ).all()
    done = {r.email_id for r in released}
    return released + [
        Recheck(p.id, p.connection_id, p.provider_message_id) for p in pending if p.id not in done
    ]
