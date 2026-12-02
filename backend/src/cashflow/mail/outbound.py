"""Outbound email: a person's decision on a draft, and the guarded send (phase 3.7;
BLUEPRINT 6 `outbound_messages`, 14 defence layer 6).

    done = await approve_message(session, who, message_id)       # the API, one transaction
    sent = await send_message(sessions, tenant_id, message_id, open_mailbox)   # send_email

**Decisions** go through the 1.4b engine (subject `outbound_message`, no amount: any role
with an `outbound_message` limit row may approve; no row → 403). A person who edited the
draft (`edit_message`) is its maker and can't also approve it. Rejected → `discarded`.
Each decision writes outbox **`ar.outbound_message.decided`** (the signaller wakes the
dispute's `CreditNoteSaga`) on top of the engine's own rows.

**The send, last and guarded** (`send_message`). In one transaction, under a per-tenant
advisory lock (so two sends can't both take the last slot):
1. the message must be `approved` (a retry finds it `sending` and goes straight to step 4;
   `sent` → nothing to do);
2. **the allowlist, again**: the contact still exists, still `is_allowlisted`, still a
   contact of the dispute's customer, and still has exactly this address (an ERP sync or
   a person may have changed it since the draft);
3. **the daily caps**, counted from this table for the tenant's calendar day (its time
   zone): at most `tenants.daily_contact_email_cap` (3) to one address and
   `tenants.daily_email_cap` (500) for the tenant; messages `sending` or `sent` count.
   A failed check → `blocked` + `blocked_reason` + audit `outbound_message.blocked` +
   outbox, nothing sent;
4. `sending` (+ `send_started_at`) is committed **before** the provider is called.
Then the mailbox's `send` with `idempotency_key` = the message id (the fake writes one
file per key; a repeat sends nothing), then one transaction → `sent` + `provider_message_id`
+ audit + outbox `ar.outbound_message.sent`.

**Why the caps are counted in Postgres, not with Redis counters** (`t:{tenant}:` keys): the
count must agree with what was actually claimed for sending, in the same transaction as the
status change. A Redis `INCR` is a second write that drifts on a crash between it and the
commit (a slot used by a mail never sent, or a send never counted), and its expiry would
need the tenant's day boundary. At 500 a day per tenant, an indexed count
(`tenant_id, to_email, send_started_at`) costs microseconds, and the table is also the
audit trail. Redis stays for request-rate limits, where a little drift is harmless.

**When the mailbox can't send** (no mailbox connected; Gmail connected without the
`gmail.send` scope, M4): back to `approved`, an open `manual_action` task, audit
`outbound_message.not_sendable`: never dropped silently. Any other permanent provider
error → `failed` + a task. A temporary one is raised (Temporal retries).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.auth import approvals
from cashflow.auth.approvals import ApprovalError, Approver, Result
from cashflow.connectors.base import PermanentConnectorError
from cashflow.connectors.mail.base import (
    MailboxConnector,
    MailboxSendNotAllowed,
    OutboundEmail,
)
from cashflow.db.enums import ActorType, ApprovalSubject, ArTaskKind, OutboundStatus, Role
from cashflow.db.models.access import Tenant
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.collections import CollectionCase
from cashflow.db.models.customers import ArTask, Contact
from cashflow.db.models.search import Dispute
from cashflow.events.outbox import add_event
from cashflow.tenancy.context import tenant_transaction

# Opens the tenant's mailbox for sending inside a tenant transaction (None: none connected).
OpenMailbox = Callable[[AsyncSession, uuid.UUID], Awaitable[MailboxConnector | None]]

# Today's sends, from the start of the day in the tenant's time zone by Postgres's clock (one
# clock for every worker).
_COUNT = text(
    "SELECT count(*) AS tenant_total,"
    " count(*) FILTER (WHERE to_email = :email) AS to_contact"
    " FROM outbound_messages WHERE status IN ('sending', 'sent')"
    " AND send_started_at >= date_trunc('day', now() AT TIME ZONE :tz) AT TIME ZONE :tz"
)


@dataclass(frozen=True, slots=True)
class Sent:
    message_id: str
    outcome: str  # sent | already_sent | blocked | not_sendable | failed | not_approved
    reason: str | None = None


async def _locked(s: AsyncSession, message_id: uuid.UUID) -> OutboundMessage:
    m = await s.get(OutboundMessage, message_id, with_for_update=True, populate_existing=True)
    if m is None:
        raise LookupError(f"outbound message {message_id} not found")
    return m


def _owner(m: OutboundMessage) -> dict[str, str | None]:
    """Whose message it is: a dispute's reply (3.7) or a collection case's reminder (4.1)."""
    return {
        "dispute_id": None if m.dispute_id is None else str(m.dispute_id),
        "collection_case_id": None if m.collection_case_id is None else str(m.collection_case_id),
    }


async def owner_customer(s: AsyncSession, m: OutboundMessage) -> uuid.UUID | None:
    """The customer the message is about: its dispute's, or its collection case's."""
    if m.dispute_id is not None:
        return await s.scalar(select(Dispute.customer_id).where(Dispute.id == m.dispute_id))
    return await s.scalar(
        select(CollectionCase.customer_id).where(CollectionCase.id == m.collection_case_id)
    )


# ------------------------------------------------------------------ decisions (API)
async def _announce(s: AsyncSession, who: Approver, message_id: uuid.UUID, result: Result) -> None:
    m = await _locked(s, message_id)  # the engine locked it already
    await add_event(
        s,
        tenant_id=who.tenant_id,
        event_type="ar.outbound_message.decided",
        aggregate_type="outbound_message",
        aggregate_id=message_id,
        payload={
            "message_id": str(message_id),
            **_owner(m),
            "status": m.status.value,
            "outcome": result.outcome.value,
        },
    )


async def approve_message(
    s: AsyncSession, who: Approver, message_id: uuid.UUID, comment: str | None = None
) -> Result:
    """Demo 4 finding 4: an edited draft is approved only when the edit passes the same code
    checks as the draft (`cashflow.collections.edit_checks`). The editor themself meets the
    engine's maker-checker refusal first."""
    m = await s.get(OutboundMessage, message_id, with_for_update=True, populate_existing=True)
    if (
        m is not None
        and m.status is OutboundStatus.DRAFT
        and m.edited_by is not None
        and m.edited_by != who.user_id
    ):
        from cashflow.collections.edit_checks import edit_issues, issues_text

        issues = await edit_issues(s, m)
        if issues:
            raise ApprovalError(
                "edit-fails-checks",
                "The edited text fails the code checks",
                422,
                detail=f"{issues_text(issues)}. Edit it again, or reject it.",
            )
    result = await approvals.approve(s, who, ApprovalSubject.OUTBOUND_MESSAGE, message_id, comment)
    await _announce(s, who, message_id, result)
    return result


async def reject_message(
    s: AsyncSession, who: Approver, message_id: uuid.UUID, comment: str | None = None
) -> Result:
    result = await approvals.reject(s, who, ApprovalSubject.OUTBOUND_MESSAGE, message_id, comment)
    await _announce(s, who, message_id, result)
    return result


async def edit_message(
    s: AsyncSession, who: Approver, message_id: uuid.UUID, *, subject: str, body: str
) -> OutboundMessage:
    """A person corrects a draft's wording (never its recipient). They become its maker:
    someone else must approve it (maker-checker)."""
    m = (
        await s.execute(
            select(OutboundMessage).where(OutboundMessage.id == message_id).with_for_update()
        )
    ).scalar_one_or_none()
    if m is None:
        raise ApprovalError("not-found", "No such message", 404)
    if m.status is not OutboundStatus.DRAFT:
        raise ApprovalError(
            "not-editable", "Only a draft can be edited", 409, f"Its status is {m.status.value}."
        )
    before = {"subject": m.subject, "body_chars": len(m.body)}
    if m.original_body is None:  # the first edit keeps the drafted text (Demo 4 #4)
        m.original_subject, m.original_body = m.subject, m.body
    m.subject, m.body, m.edited_by = subject, body, who.user_id
    await s.flush()
    await audit.append(
        s,
        tenant_id=who.tenant_id,
        actor_type=ActorType.USER,
        actor_id=who.user_id,
        action="outbound_message.edited",
        subject_type="outbound_message",
        subject_id=m.id,
        details={"before": before, "after": {"subject": subject, "body_chars": len(body)}},
    )
    return m


# ------------------------------------------------------------------ the guarded send
async def blocked_reason(s: AsyncSession, m: OutboundMessage) -> str | None:
    """Steps 2 and 3 of the module docstring (call under the tenant's send lock)."""
    contact = await s.get(Contact, m.to_contact_id)
    customer_id = await owner_customer(s, m)
    if (
        contact is None
        or not contact.is_allowlisted
        or contact.customer_id != customer_id
        or contact.email != m.to_email
    ):
        return "not_allowlisted"
    tenant = (
        await s.execute(
            select(Tenant.timezone, Tenant.daily_email_cap, Tenant.daily_contact_email_cap)
        )
    ).one()
    counts = (await s.execute(_COUNT, {"tz": tenant.timezone, "email": m.to_email})).one()
    if counts.to_contact >= tenant.daily_contact_email_cap:
        return "contact_daily_cap"
    if counts.tenant_total >= tenant.daily_email_cap:
        return "tenant_daily_cap"
    return None


async def _task(
    s: AsyncSession, tenant_id: uuid.UUID, m: OutboundMessage, title: str, why: str
) -> uuid.UUID:
    """One open task per message and reason (a retried activity adds none)."""
    existing = await s.scalar(
        select(ArTask.id).where(
            ArTask.details["message_id"].astext == str(m.id),
            ArTask.details["reason"].astext == why,
            ArTask.status == "open",
        )
    )
    if existing is not None:
        return existing
    task = ArTask(
        tenant_id=tenant_id,
        kind=ArTaskKind.MANUAL_ACTION,
        title=title,
        details={"message_id": str(m.id), **_owner(m), "reason": why},
        assignee_role=Role.ANALYST,
    )
    s.add(task)
    await s.flush()
    return task.id


async def _log(
    s: AsyncSession, tenant_id: uuid.UUID, m: OutboundMessage, action: str, **details: Any
) -> None:
    facts = {"message_id": str(m.id), **_owner(m), "to": m.to_email}
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action=f"outbound_message.{action}",
        subject_type="outbound_message",
        subject_id=m.id,
        details=facts | details,
    )
    if action in ("blocked", "sent", "failed"):
        await add_event(
            s,
            tenant_id=tenant_id,
            event_type=f"ar.outbound_message.{action}",
            aggregate_type="outbound_message",
            aggregate_id=m.id,
            payload=facts | {k: v for k, v in details.items() if k != "error"},
        )


async def _claim(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    message_id: uuid.UUID,
    open_mailbox: OpenMailbox,
) -> tuple[Sent | None, OutboundEmail | None, MailboxConnector | None]:
    async with tenant_transaction(sessions, tenant_id) as s:
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('email-send:' || :t, 0))"),
            {"t": str(tenant_id)},
        )
        m = (
            await s.execute(
                select(OutboundMessage).where(OutboundMessage.id == message_id).with_for_update()
            )
        ).scalar_one_or_none()
        if m is None:
            raise LookupError(f"outbound message {message_id} not found")
        if m.status is OutboundStatus.SENT:
            return Sent(str(m.id), "already_sent"), None, None
        if m.status not in (OutboundStatus.APPROVED, OutboundStatus.SENDING):
            return Sent(str(m.id), "not_approved", m.status.value), None, None
        if m.status is OutboundStatus.APPROVED:
            why = await blocked_reason(s, m)
            if why is not None:
                m.status, m.blocked_reason = OutboundStatus.BLOCKED, why
                await s.flush()
                await _log(s, tenant_id, m, "blocked", reason=why)
                return Sent(str(m.id), "blocked", why), None, None
        mailbox = await open_mailbox(s, tenant_id)
        if mailbox is None:
            await _not_sendable(s, tenant_id, m, "no mailbox is connected for sending")
            return Sent(str(m.id), "not_sendable", "no_mailbox"), None, None
        email = OutboundEmail(str(m.id), m.to_email, m.subject, m.body)
        await s.execute(
            update(OutboundMessage)
            .where(OutboundMessage.id == m.id)
            .values(
                status=OutboundStatus.SENDING,
                # A retry keeps the first start: the cap counts the message once, on its day.
                send_started_at=func.coalesce(OutboundMessage.send_started_at, func.now()),
                updated_at=func.now(),
            )
            .execution_options(synchronize_session=False)
        )
    return None, email, mailbox


async def _not_sendable(
    s: AsyncSession, tenant_id: uuid.UUID, m: OutboundMessage, why: str
) -> None:
    m.status, m.send_started_at, m.last_error = OutboundStatus.APPROVED, None, why
    await s.flush()
    task_id = await _task(
        s,
        tenant_id,
        m,
        f"Send by hand or connect a mailbox that can send: {m.to_email}",
        "not_sendable",
    )
    await _log(s, tenant_id, m, "not_sendable", reason=why, task_id=str(task_id))


async def send_message(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    message_id: uuid.UUID,
    open_mailbox: OpenMailbox,
) -> Sent:
    done, email, mailbox = await _claim(sessions, tenant_id, message_id, open_mailbox)
    if done is not None:
        return done
    if email is None or mailbox is None:  # pragma: no cover - _claim returns one or the other
        raise LookupError(f"outbound message {message_id}: nothing to send")
    try:
        sent = await mailbox.send(email)
    except MailboxSendNotAllowed as exc:
        async with tenant_transaction(sessions, tenant_id) as s:
            m = await _locked(s, message_id)
            await _not_sendable(s, tenant_id, m, str(exc))
        return Sent(str(message_id), "not_sendable", str(exc))
    except PermanentConnectorError as exc:
        async with tenant_transaction(sessions, tenant_id) as s:
            m = await _locked(s, message_id)
            m.status, m.last_error = OutboundStatus.FAILED, str(exc)[:500]
            await s.flush()
            task_id = await _task(s, tenant_id, m, f"Email to {m.to_email} failed", "send_failed")
            await _log(s, tenant_id, m, "failed", error=str(exc)[:500], task_id=str(task_id))
        return Sent(str(message_id), "failed", str(exc))
    finally:
        await mailbox.aclose()
    async with tenant_transaction(sessions, tenant_id) as s:
        moved = (
            await s.execute(
                update(OutboundMessage)
                .where(
                    OutboundMessage.id == message_id,
                    OutboundMessage.status == OutboundStatus.SENDING,
                )
                .values(
                    status=OutboundStatus.SENT,
                    sent_at=func.now(),
                    provider_message_id=sent.provider_message_id,
                    last_error=None,
                    updated_at=func.now(),
                )
                .returning(OutboundMessage.id)
            )
        ).scalar_one_or_none()
        m = await _locked(s, message_id)
        if moved is None:
            return Sent(str(message_id), "already_sent")
        await _log(
            s,
            tenant_id,
            m,
            "sent",
            provider_message_id=sent.provider_message_id,
            repeat=not sent.created,
        )
    return Sent(str(message_id), "sent")


async def fail_message(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    message_id: uuid.UUID,
    why: str,
) -> None:
    """The saga's compensation for a send that failed for good (retries exhausted): a
    message not yet sent → `failed` + a task. A sent one is left alone."""
    async with tenant_transaction(sessions, tenant_id) as s:
        m = await s.get(OutboundMessage, message_id, with_for_update=True)
        if m is None or m.status not in (OutboundStatus.APPROVED, OutboundStatus.SENDING):
            return
        m.status, m.last_error = OutboundStatus.FAILED, why[:500]
        await s.flush()
        task_id = await _task(s, tenant_id, m, f"Email to {m.to_email} failed", "send_failed")
        await _log(s, tenant_id, m, "failed", error=why[:500], task_id=str(task_id))
