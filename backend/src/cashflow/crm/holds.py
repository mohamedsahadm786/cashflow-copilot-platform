"""Sales holds (phase 4.0, ADR-021; the rule approved by the user on 29 Nov 2026).

    verdict, why_not = judge(deal, settings, today)          # the rule, pure
    report = await evaluate_sales_holds(sm, tenant_id, today=today)   # after every sync + daily
    hold = await release_sales_hold(s, tenant_id=…, user_id=…, hold_id=…, comment=…)
    info = await is_on_sales_hold(s, tenant_id, customer_id)          # 4.1 (dunning) calls it

**The rule.** A customer is on a sales hold while one of its CRM deals is
- open (not won, not lost, not deleted), on an account linked to it,
- for **at least** `tenants.sales_hold_min_amount` (default AED 100,000.00) **in AED**, and
- closing **within** `tenants.sales_hold_window_days` (default 90) of **today, the UAE date**:
  `today <= close_date <= today + window` (day 90 is inside, day 91 and yesterday are not).
A deal in another currency is never compared (no exchange rates here): no hold, one task
"check the deal currency" for a person instead. `today` is always passed in (never read from
an email, a CRM record or the machine's time zone): `uae_today()` in production, a fixed date
in tests.

**Idempotent.** One active hold per customer and deal (a partial unique index); evaluating
twice opens nothing the second time. Every hold opened or released writes, in **one
transaction**: the hold row, its `sales_hold` task (open / done), an audit row and an outbox
event `sales_hold.opened` / `sales_hold.released` (ADR-006). A per-tenant advisory lock keeps
the 15-minute run and the daily run from evaluating at the same time.

**Released** when
- a person releases it (`release_sales_hold`: a controller or tenant admin, permission
  `release_sales_hold`; who, when and a comment are recorded; the screen shows "confirm with
  <account owner>"). A deal a person released is not held again while its amount stays at
  or below what they saw; a bigger amount asks again;
- or the deal no longer qualifies: closed (won or lost) → `deal_closed`; its close date left
  the window (passed, or moved further out) → `out_of_window`; deleted in the CRM →
  `deal_deleted`; the amount fell below the minimum (or the minimum was raised) →
  `below_amount`; the currency is no longer AED → `not_aed`; the account no longer links to
  the customer → `unlinked`; the CRM disconnected → `crm_disconnected`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import (
    ActorType,
    ArTaskKind,
    ArTaskStatus,
    Role,
    SalesHoldRelease,
    SalesHoldStatus,
)
from cashflow.db.models.access import Tenant
from cashflow.db.models.crm import CrmOpportunity, CustomerRelationship, SalesHold
from cashflow.db.models.customers import ArTask, Customer
from cashflow.events.outbox import add_event
from cashflow.tenancy.context import tenant_transaction

UAE = ZoneInfo("Asia/Dubai")
AED = "AED"
HOLD_REASON = "sales_hold"  # ar_tasks.details.reason of a hold's task
CURRENCY_REASON = "check_deal_currency"  # … of the "check the deal currency" task
COMMENT_MAX = 500
_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('sales_hold:' || CAST(:t AS text), 0))"


def uae_today(now: dt.datetime | None = None) -> dt.date:
    """Today in the UAE (Asia/Dubai, UTC+4, no daylight saving): the rule's only clock."""
    return (now or dt.datetime.now(dt.UTC)).astimezone(UAE).date()


@dataclass(frozen=True, slots=True)
class HoldSettings:
    min_amount: Decimal = Decimal("100000.00")
    window_days: int = 90


@dataclass(frozen=True, slots=True)
class DealFacts:
    amount: Decimal | None
    currency: str | None
    close_date: dt.date | None
    is_closed: bool
    linked: bool = True  # the deal's account links to the customer in question
    deleted: bool = False


class Verdict(StrEnum):
    HOLD = "hold"
    CURRENCY_TASK = "currency_task"
    NONE = "none"


def judge(
    deal: DealFacts, settings: HoldSettings, today: dt.date
) -> tuple[Verdict, SalesHoldRelease | None]:
    """The rule. For NONE (and CURRENCY_TASK) also why an active hold would be released."""
    if deal.deleted:
        return Verdict.NONE, SalesHoldRelease.DEAL_DELETED
    if not deal.linked:
        return Verdict.NONE, SalesHoldRelease.UNLINKED
    if deal.is_closed:
        return Verdict.NONE, SalesHoldRelease.DEAL_CLOSED
    last_day = today + dt.timedelta(days=settings.window_days)
    if deal.close_date is None or not today <= deal.close_date <= last_day:
        return Verdict.NONE, SalesHoldRelease.OUT_OF_WINDOW
    if deal.amount is None or deal.amount <= 0:
        return Verdict.NONE, SalesHoldRelease.BELOW_AMOUNT
    if deal.currency != AED:
        return Verdict.CURRENCY_TASK, SalesHoldRelease.NOT_AED
    if deal.amount < settings.min_amount:
        return Verdict.NONE, SalesHoldRelease.BELOW_AMOUNT
    return Verdict.HOLD, None


@dataclass(frozen=True, slots=True)
class HoldInfo:
    """What 4.1 (dunning) needs to pause and to say why."""

    hold_id: uuid.UUID
    customer_id: uuid.UUID
    opportunity_name: str
    amount: Decimal
    currency: str
    close_date: dt.date
    owner_name: str | None  # "confirm with <owner>"
    opened_at: dt.datetime


@dataclass
class HoldReport:
    opened: int = 0
    released: int = 0
    kept: int = 0  # active and still qualifying
    suppressed: int = 0  # qualifies, but a person released it at this amount
    currency_tasks_opened: int = 0
    currency_tasks_closed: int = 0

    @property
    def changed(self) -> int:
        return self.opened + self.released + self.currency_tasks_opened + self.currency_tasks_closed


class HoldError(Exception):
    """A refused release, for the API (RFC 9457 slug, title, status)."""

    def __init__(self, slug: str, title: str, status: int, detail: str | None = None) -> None:
        super().__init__(title)
        self.slug, self.title, self.status, self.detail = slug, title, status, detail


async def hold_settings(s: AsyncSession) -> HoldSettings:
    row = (
        await s.execute(select(Tenant.sales_hold_min_amount, Tenant.sales_hold_window_days))
    ).one()
    return HoldSettings(row.sales_hold_min_amount, row.sales_hold_window_days)


def _facts(o: CrmOpportunity, customer_id: uuid.UUID) -> DealFacts:
    return DealFacts(
        amount=o.amount,
        currency=o.currency,
        close_date=o.close_date,
        is_closed=o.is_closed,
        linked=o.customer_id == customer_id,
        deleted=o.deleted_at is not None,
    )


def _money(amount: Decimal, currency: str) -> str:
    return f"{currency} {amount:,.2f}"


# ------------------------------------------------------------------ open / release
async def _open(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    o: CrmOpportunity,
    customer_name: str,
    owner_name: str | None,
) -> bool:
    if o.customer_id is None or o.amount is None or o.close_date is None:
        return False  # judge() never says HOLD for these; a guard for the type checker
    currency = o.currency or AED
    found = await s.execute(
        text(
            "INSERT INTO sales_holds (tenant_id, customer_id, opportunity_id, amount, currency,"
            " close_date, opportunity_name, owner_name)"
            " VALUES (:t, :c, :o, :a, :cur, :d, :n, :w)"
            " ON CONFLICT (tenant_id, customer_id, opportunity_id) WHERE status = 'active'"
            " DO NOTHING RETURNING id"
        ),
        {
            "t": tenant_id,
            "c": o.customer_id,
            "o": o.id,
            "a": o.amount,
            "cur": currency,
            "d": o.close_date,
            "n": o.name,
            "w": owner_name,
        },
    )
    hold_id = found.scalar_one_or_none()
    if hold_id is None:
        return False  # already active (a concurrent run won): nothing new
    amount = _money(o.amount, currency)
    confirm = f" (confirm with {owner_name})" if owner_name else ""
    s.add(
        ArTask(
            tenant_id=tenant_id,
            kind=ArTaskKind.SALES_HOLD,
            title=(
                f"Sales hold: {customer_name} has an open deal of {amount} closing "
                f"{o.close_date:%d %b %Y}{confirm}"
            )[:300],
            details={
                "reason": HOLD_REASON,
                "sales_hold_id": str(hold_id),
                "customer_id": str(o.customer_id),
                "opportunity_id": str(o.id),
                "amount": f"{o.amount:.2f}",
                "currency": currency,
                "close_date": o.close_date.isoformat(),
                "owner_name": owner_name,
            },
            assignee_role=Role.CONTROLLER,
        )
    )
    details = {
        "sales_hold_id": str(hold_id),
        "customer_id": str(o.customer_id),
        "opportunity_id": str(o.id),
        "crm_opportunity_id": o.crm_opportunity_id,
        "amount": f"{o.amount:.2f}",
        "currency": currency,
        "close_date": o.close_date.isoformat(),
        "owner_name": owner_name,
    }
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.SYSTEM,
        actor_id=None,
        action="sales_hold.opened",
        subject_type="sales_hold",
        subject_id=hold_id,
        details=details,
    )
    await add_event(
        s,
        tenant_id=tenant_id,
        event_type="sales_hold.opened",
        aggregate_type="sales_hold",
        aggregate_id=hold_id,
        payload=details,
    )
    return True


async def _release(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    hold: SalesHold,
    reason: SalesHoldRelease,
    *,
    user_id: uuid.UUID | None = None,
    comment: str | None = None,
) -> None:
    hold.status = SalesHoldStatus.RELEASED
    hold.release_reason = reason
    hold.released_at = dt.datetime.now(dt.UTC)
    hold.released_by = user_id
    hold.comment = comment
    await s.flush()
    await s.execute(
        update(ArTask)
        .where(
            ArTask.kind == ArTaskKind.SALES_HOLD,
            ArTask.status == ArTaskStatus.OPEN,
            ArTask.details["sales_hold_id"].astext == str(hold.id),
        )
        .values(status=ArTaskStatus.DONE, updated_at=func.now())
    )
    details: dict[str, Any] = {
        "sales_hold_id": str(hold.id),
        "customer_id": str(hold.customer_id),
        "opportunity_id": str(hold.opportunity_id),
        "reason": reason.value,
        "released_by": str(user_id) if user_id else None,
    }
    await audit.append(
        s,
        tenant_id=tenant_id,
        actor_type=ActorType.USER if user_id else ActorType.SYSTEM,
        actor_id=user_id,
        action="sales_hold.released",
        subject_type="sales_hold",
        subject_id=hold.id,
        # The comment is the person's own words: in the audit row (who decided and why),
        # not in the event (consumers act on the reason, not on free text).
        details={**details, "comment": comment, "owner_name": hold.owner_name},
    )
    await add_event(
        s,
        tenant_id=tenant_id,
        event_type="sales_hold.released",
        aggregate_type="sales_hold",
        aggregate_id=hold.id,
        payload=details,
    )


# ------------------------------------------------------------------ the evaluation
async def _currency_tasks(
    s: AsyncSession,
    tenant_id: uuid.UUID,
    wanted: dict[uuid.UUID, tuple[CrmOpportunity, str]],
    report: HoldReport,
) -> None:
    """One open "check the deal currency" task per non-AED deal that would otherwise be
    judged; closed when the deal no longer needs it."""
    open_tasks = (
        (
            await s.execute(
                select(ArTask).where(
                    ArTask.kind == ArTaskKind.SALES_HOLD,
                    ArTask.status == ArTaskStatus.OPEN,
                    ArTask.details["reason"].astext == CURRENCY_REASON,
                )
            )
        )
        .scalars()
        .all()
    )
    have = {t.details.get("opportunity_id"): t for t in open_tasks}
    for opp_id, (o, customer_name) in wanted.items():
        if str(opp_id) in have:
            continue
        amount = "no amount" if o.amount is None else _money(o.amount, o.currency or "???")
        s.add(
            ArTask(
                tenant_id=tenant_id,
                kind=ArTaskKind.SALES_HOLD,
                title=(
                    f'Check the deal currency: {customer_name}\'s open deal "{o.name}" is '
                    f"{amount}, not AED (no automatic sales hold)"
                )[:300],
                details={
                    "reason": CURRENCY_REASON,
                    "opportunity_id": str(opp_id),
                    "customer_id": str(o.customer_id),
                    "currency": o.currency,
                    "amount": None if o.amount is None else f"{o.amount:.2f}",
                },
                assignee_role=Role.CONTROLLER,
            )
        )
        report.currency_tasks_opened += 1
    for opp_key, task in have.items():
        if opp_key not in {str(k) for k in wanted}:
            task.status = ArTaskStatus.DONE
            report.currency_tasks_closed += 1
    await s.flush()


async def evaluate_in_session(
    s: AsyncSession, tenant_id: uuid.UUID, *, today: dt.date
) -> HoldReport:
    """The whole evaluation inside the caller's tenant transaction."""
    await s.execute(text(_LOCK), {"t": str(tenant_id)})
    settings = await hold_settings(s)
    report = HoldReport()
    active = (
        (await s.execute(select(SalesHold).where(SalesHold.status == SalesHoldStatus.ACTIVE)))
        .scalars()
        .all()
    )
    held_opps = {h.opportunity_id for h in active}
    rows = (
        await s.execute(
            select(CrmOpportunity, Customer.name, CustomerRelationship.owner_name)
            .outerjoin(Customer, Customer.id == CrmOpportunity.customer_id)
            .outerjoin(
                CustomerRelationship,
                (CustomerRelationship.connection_id == CrmOpportunity.connection_id)
                & (CustomerRelationship.crm_account_id == CrmOpportunity.crm_account_id),
            )
            .where(CrmOpportunity.customer_id.is_not(None) | CrmOpportunity.id.in_(held_opps))
        )
    ).all()
    deals = {o.id: (o, name or "", owner) for o, name, owner in rows}

    # 1. Active holds that no longer qualify are released (and their tasks closed).
    for hold in active:
        found = deals.get(hold.opportunity_id)
        if found is None:
            await _release(s, tenant_id, hold, SalesHoldRelease.DEAL_DELETED)
            report.released += 1
            continue
        verdict, why = judge(_facts(found[0], hold.customer_id), settings, today)
        if verdict is Verdict.HOLD:
            report.kept += 1
        else:
            await _release(s, tenant_id, hold, why or SalesHoldRelease.BELOW_AMOUNT)
            report.released += 1
    still_active = {
        (h.customer_id, h.opportunity_id) for h in active if h.status is SalesHoldStatus.ACTIVE
    }

    # 2. Qualifying deals without an active hold get one (unless a person released it).
    released_by_person = {
        (r.customer_id, r.opportunity_id): r.top
        for r in (
            await s.execute(
                select(
                    SalesHold.customer_id,
                    SalesHold.opportunity_id,
                    func.max(SalesHold.amount).label("top"),
                )
                .where(SalesHold.release_reason == SalesHoldRelease.BY_PERSON)
                .group_by(SalesHold.customer_id, SalesHold.opportunity_id)
            )
        ).all()
    }
    currency: dict[uuid.UUID, tuple[CrmOpportunity, str]] = {}
    for o, customer_name, owner in deals.values():
        if o.customer_id is None:
            continue
        verdict, _ = judge(_facts(o, o.customer_id), settings, today)
        if verdict is Verdict.CURRENCY_TASK:
            currency[o.id] = (o, customer_name)
            continue
        if verdict is not Verdict.HOLD or (o.customer_id, o.id) in still_active:
            continue
        top = released_by_person.get((o.customer_id, o.id))
        if top is not None and o.amount is not None and o.amount <= top:
            report.suppressed += 1  # a person decided at this amount: not asked again
            continue
        if await _open(s, tenant_id, o, customer_name, owner):
            report.opened += 1

    # 3. The "check the deal currency" tasks follow the non-AED deals.
    await _currency_tasks(s, tenant_id, currency, report)
    return report


async def evaluate_sales_holds(
    sm: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, *, today: dt.date
) -> HoldReport:
    async with tenant_transaction(sm, tenant_id) as s:
        return await evaluate_in_session(s, tenant_id, today=today)


async def release_sales_hold(
    s: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    hold_id: uuid.UUID,
    comment: str,
) -> SalesHold:
    """A person's release (the API checks the permission first). In the caller's
    transaction: the hold, its task, audit and outbox together."""
    cleaned = comment.strip()
    if not 1 <= len(cleaned) <= COMMENT_MAX:
        raise HoldError(
            "comment-required",
            "Say why the hold can go",
            422,
            f"A comment of 1 to {COMMENT_MAX} characters is required.",
        )
    hold = (
        await s.execute(select(SalesHold).where(SalesHold.id == hold_id).with_for_update())
    ).scalar_one_or_none()
    if hold is None:
        raise HoldError("not-found", "No such sales hold", 404)
    if hold.status is not SalesHoldStatus.ACTIVE:
        raise HoldError(
            "hold-not-active",
            "This sales hold is already released",
            409,
            f"Released ({hold.release_reason.value if hold.release_reason else 'unknown'}).",
        )
    await _release(s, tenant_id, hold, SalesHoldRelease.BY_PERSON, user_id=user_id, comment=cleaned)
    await s.refresh(hold)
    return hold


async def release_all(s: AsyncSession, tenant_id: uuid.UUID, reason: SalesHoldRelease) -> int:
    """Every active hold of the tenant, e.g. when the CRM is disconnected; the currency
    tasks close too (nothing would ever close them otherwise)."""
    await s.execute(text(_LOCK), {"t": str(tenant_id)})
    active = (
        (await s.execute(select(SalesHold).where(SalesHold.status == SalesHoldStatus.ACTIVE)))
        .scalars()
        .all()
    )
    for hold in active:
        await _release(s, tenant_id, hold, reason)
    await s.execute(
        update(ArTask)
        .where(
            ArTask.kind == ArTaskKind.SALES_HOLD,
            ArTask.status == ArTaskStatus.OPEN,
            ArTask.details["reason"].astext == CURRENCY_REASON,
        )
        .values(status=ArTaskStatus.DONE, updated_at=func.now())
    )
    return len(active)


async def is_on_sales_hold(
    s: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID
) -> HoldInfo | None:
    """The customer's active hold (the newest when a customer has several deals held), or
    None. For 4.1: a reminder is not drafted while this returns a hold. `s` is the tenant's
    session (RLS); `tenant_id` is matched too, so a wrong session can't answer for another."""
    hold = (
        await s.execute(
            select(SalesHold)
            .where(
                SalesHold.tenant_id == tenant_id,
                SalesHold.customer_id == customer_id,
                SalesHold.status == SalesHoldStatus.ACTIVE,
            )
            .order_by(SalesHold.opened_at.desc(), SalesHold.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if hold is None:
        return None
    return HoldInfo(
        hold_id=hold.id,
        customer_id=hold.customer_id,
        opportunity_name=hold.opportunity_name,
        amount=hold.amount,
        currency=hold.currency,
        close_date=hold.close_date,
        owner_name=hold.owner_name,
        opened_at=hold.opened_at,
    )
