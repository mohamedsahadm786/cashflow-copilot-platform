"""Approvals: amount limits per role, two steps, maker-checker (docs/BLUEPRINT.md section 7).

Rules:
1. Limits are per tenant, per role, per action type (`approval_limits`). **No row = that role
   can't decide on that action at all.**
2. At or under your limit, one human approval is final: the AI made the suggestion (the
   "maker"), the human is the "checker".
3. Over your limit but within someone's, your approval is **step 1** and the item waits for
   a higher limit (`awaiting_controller`). The final approver must be a **different person**.
4. Over **every** limit in the tenant, nobody approves it here: it becomes a manual task to
   handle in the ERP, and leaves the review queue (`needs_manual_action`).
5. **Dual approval (3.7b, optional per tenant and action):** above the tenant's
   `dual_approval_rules.above_amount`, the first approval is always step 1, even from someone
   whose limit covers the amount, and a **different** person within their own limit must
   finish it ("four eyes"). Some companies require two signatures on large payments, others
   don't: it is the tenant's choice, set in the settings tab.
6. **Strict dual approval (3.7b follow-up, per tenant, default ON):** above that amount *both*
   people must be within their own limit ("any two authorised signatories"). A first
   approval from someone whose limit doesn't cover the amount is refused
   (`not-authorised-for-dual-approval`, 403) and nothing is recorded. Strict off: rule 3
   applies above the dual amount too (over your limit → step 1, a higher limit finishes).
   Below the dual amount, or with no dual rule, strict changes nothing.

Limits and the dual-approval rule are read **when someone decides**, inside the decision's
transaction, never copied onto the item when it was proposed: an item waiting for approval is
judged by the rules in force at the moment of the click (a lowered limit applies at once).

Everything happens in the caller's transaction, after the item is locked (`FOR UPDATE`), so
two people clicking at the same moment are decided one after the other, never both.
Each decision writes an `approvals` row, an outbox event (`ar.approval.recorded`) and an
audit-log row, all in the same transaction.

Amounts and limits are both in the tenant's currency (AED for every v1 tenant).

**Subjects** (3.7 added two): `payment_proposal` (1.4b), `credit_note` (the decision on a
dispute's recommendation: `subject_id` = `disputes.decision_id`, the amount = the credit the
person approves, none for a decision that credits nothing) and `outbound_message` (an email
draft; no amount). Each adapter speaks the engine's words (`pending_review`,
`awaiting_controller`, `approved`, `rejected`, `needs_manual_action`) and maps them to its
own table's statuses, so the algorithm below is the same for all three.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.audit import log as audit
from cashflow.db.enums import (
    ActionType,
    ActorType,
    AllocationStatus,
    ApprovalSubject,
    ArTaskKind,
    Decision,
    DisputeOutcome,
    DisputeStatus,
    OutboundStatus,
    Role,
)
from cashflow.db.models.access import ApprovalLimit, DualApprovalRule, Tenant
from cashflow.db.models.actions import OutboundMessage
from cashflow.db.models.cash import PaymentAllocation
from cashflow.db.models.customers import ArTask
from cashflow.db.models.ledger import Approval
from cashflow.db.models.search import Dispute
from cashflow.events.outbox import add_event

PENDING = AllocationStatus.PENDING_REVIEW.value
AWAITING = AllocationStatus.AWAITING_CONTROLLER.value
REVIEWABLE = frozenset({PENDING, AWAITING})

# Section 5.1. A new tenant starts with these; its tenant_admin can change them.
DEFAULT_LIMITS: tuple[tuple[Role, ActionType, Decimal | None], ...] = (
    (Role.ANALYST, ActionType.PAYMENT_ALLOCATION, Decimal("25000.00")),
    (Role.ANALYST, ActionType.CREDIT_NOTE, Decimal("5000.00")),
    (Role.ANALYST, ActionType.OUTBOUND_MESSAGE, None),
    (Role.CONTROLLER, ActionType.PAYMENT_ALLOCATION, Decimal("250000.00")),
    (Role.CONTROLLER, ActionType.CREDIT_NOTE, Decimal("50000.00")),
    (Role.CONTROLLER, ActionType.OUTBOUND_MESSAGE, None),
)


class Outcome(StrEnum):
    APPROVED = "approved"  # final
    AWAITING_CONTROLLER = "awaiting_controller"  # step 1 recorded, a higher limit must finish
    REJECTED = "rejected"  # final
    NEEDS_MANUAL_ACTION = "needs_manual_action"  # above every limit: a task for the ERP


class ApprovalError(Exception):
    """A refused decision. `slug` and `status` become the problem+json answer."""

    def __init__(self, slug: str, title: str, status: int, detail: str | None = None) -> None:
        super().__init__(title)
        self.slug, self.title, self.status, self.detail = slug, title, status, detail


@dataclass(frozen=True, slots=True)
class Approver:
    """Who decides. Always built from the verified token, never from the request body."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: Role


@dataclass(frozen=True, slots=True)
class Result:
    outcome: Outcome
    subject_type: ApprovalSubject
    subject_id: uuid.UUID
    amount: Decimal | None
    approval_id: uuid.UUID | None = None
    step: int | None = None
    is_final: bool = False
    needs_role: Role | None = None
    task_id: uuid.UUID | None = None
    # True when this step 1 is only because of the tenant's dual-approval rule (3.7b): the
    # approver's limit covered the amount, but a second, different person must finish it.
    dual_approval: bool = False

    def as_json(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "subject_type": self.subject_type.value,
            "subject_id": str(self.subject_id),
            "amount": None if self.amount is None else f"{self.amount:.2f}",
            "approval_id": None if self.approval_id is None else str(self.approval_id),
            "step": self.step,
            "is_final": self.is_final,
            "needs_role": None if self.needs_role is None else self.needs_role.value,
            "task_id": None if self.task_id is None else str(self.task_id),
            "dual_approval": self.dual_approval,
        }


# ------------------------------------------------------------------ the things approved
@dataclass(frozen=True, slots=True)
class Locked:
    status: str
    amount: Decimal | None
    invoice_ids: Sequence[uuid.UUID] = ()
    # The person who made the suggestion, when a human made it (a manual match, 1.9).
    # None = the system/AI made it, and one human approval is a valid check (rule 2).
    maker: uuid.UUID | None = None
    # 4.1: only these roles may decide on it at all (a final notice: controller and up);
    # None = any role with a limit row for the action.
    roles: frozenset[Role] | None = None


class Subject(Protocol):
    """One kind of approvable item. Credit notes and outbound messages join with their
    tables (phase 2.x); each only has to say how to lock it and how to change its status."""

    subject_type: ApprovalSubject
    action_type: ActionType

    async def lock(self, s: AsyncSession, subject_id: uuid.UUID) -> Locked | None: ...

    async def set_status(
        self, s: AsyncSession, subject_id: uuid.UUID, status: str, final_approver: uuid.UUID | None
    ) -> None: ...


class PaymentProposal:
    """All `payment_allocations` rows that share a `proposal_id` (e.g. one AED 78,500 payment
    split over two invoices). They are approved or rejected together, for their total."""

    subject_type = ApprovalSubject.PAYMENT_PROPOSAL
    action_type = ActionType.PAYMENT_ALLOCATION

    async def lock(self, s: AsyncSession, subject_id: uuid.UUID) -> Locked | None:
        rows = (
            (
                await s.execute(
                    select(PaymentAllocation)
                    .where(PaymentAllocation.proposal_id == subject_id)
                    .order_by(PaymentAllocation.id)  # a fixed lock order: no deadlocks
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return None
        statuses = {r.status.value for r in rows}
        if len(statuses) != 1:
            raise ApprovalError(
                "inconsistent-subject", "The proposal's rows disagree on their status", 409
            )
        makers = {c.get("by") for c in rows[0].citations if c.get("kind") == "manual"}
        return Locked(
            status=statuses.pop(),
            amount=sum((r.amount for r in rows), Decimal("0")),
            invoice_ids=[r.invoice_id for r in rows],
            maker=uuid.UUID(makers.pop()) if makers else None,
        )

    async def set_status(
        self, s: AsyncSession, subject_id: uuid.UUID, status: str, final_approver: uuid.UUID | None
    ) -> None:
        values: dict[str, Any] = {"status": status}
        if status == AllocationStatus.APPROVED.value:
            values["approved_by"] = final_approver
        await s.execute(
            update(PaymentAllocation)
            .where(PaymentAllocation.proposal_id == subject_id)
            .values(**values)
        )


UAE = dt.timezone(dt.timedelta(hours=4))  # Asia/Dubai: no daylight saving

# The dispute's statuses in the engine's words, and back.
_DISPUTE_TO_ENGINE = {
    DisputeStatus.RECOMMENDED: PENDING,
    DisputeStatus.AWAITING_CONTROLLER: AWAITING,
}
_ENGINE_TO_DISPUTE = {
    AllocationStatus.APPROVED.value: DisputeStatus.APPROVED,
    AWAITING: DisputeStatus.AWAITING_CONTROLLER,
    AllocationStatus.REJECTED.value: DisputeStatus.CLOSED_NO_ACTION,
    AllocationStatus.NEEDS_MANUAL_ACTION.value: DisputeStatus.NEEDS_MANUAL_ACTION,
}


class DisputeDecision:
    """The decision on a dispute's recommendation (3.7). `subject_id` is the dispute's
    `decision_id` (this round of approvals), the amount the credit being approved
    (`decided_amount`, written by `cashflow.disputes.decisions` before the engine runs;
    None for a decision that credits nothing, which any credit-note approver may take).
    Rejected → `closed_no_action` with outcome `no_action`, in the same UPDATE (the
    database requires an outcome exactly when a dispute is closed)."""

    subject_type = ApprovalSubject.CREDIT_NOTE
    action_type = ActionType.CREDIT_NOTE

    async def lock(self, s: AsyncSession, subject_id: uuid.UUID) -> Locked | None:
        d = (
            await s.execute(
                select(Dispute).where(Dispute.decision_id == subject_id).with_for_update()
            )
        ).scalar_one_or_none()
        if d is None:
            return None
        return Locked(
            status=_DISPUTE_TO_ENGINE.get(d.status, d.status.value),
            amount=d.decided_amount,
            invoice_ids=[d.invoice_id] if d.invoice_id is not None else [],
        )

    async def set_status(
        self, s: AsyncSession, subject_id: uuid.UUID, status: str, final_approver: uuid.UUID | None
    ) -> None:
        new = _ENGINE_TO_DISPUTE[status]
        values: dict[str, Any] = {"status": new, "updated_at": func.now()}
        if new is DisputeStatus.CLOSED_NO_ACTION:
            values |= {
                "outcome": DisputeOutcome.NO_ACTION,
                "resolved_on": dt.datetime.now(UAE).date(),
            }
        await s.execute(update(Dispute).where(Dispute.decision_id == subject_id).values(**values))


class OutboundMessageSubject:
    """An email draft (3.7). No amount: anyone whose role has an `outbound_message` row
    may approve (NULL max_amount). The person who edited the draft is its maker and can't
    approve it too. Rejected → `discarded`."""

    subject_type = ApprovalSubject.OUTBOUND_MESSAGE
    action_type = ActionType.OUTBOUND_MESSAGE

    async def lock(self, s: AsyncSession, subject_id: uuid.UUID) -> Locked | None:
        m = (
            await s.execute(
                select(OutboundMessage).where(OutboundMessage.id == subject_id).with_for_update()
            )
        ).scalar_one_or_none()
        if m is None:
            return None
        status = PENDING if m.status is OutboundStatus.DRAFT else m.status.value
        return Locked(
            status=status, amount=None, maker=m.edited_by, roles=message_roles(m.required_role)
        )

    async def set_status(
        self, s: AsyncSession, subject_id: uuid.UUID, status: str, final_approver: uuid.UUID | None
    ) -> None:
        values: dict[str, Any] = {"updated_at": func.now()}
        if status == AllocationStatus.APPROVED.value:
            values |= {"status": OutboundStatus.APPROVED, "approved_by": final_approver}
        elif status == AllocationStatus.REJECTED.value:
            values["status"] = OutboundStatus.DISCARDED
        else:  # pragma: no cover - a message has no amount, so no step 1 and no manual task
            raise ApprovalError("not-reviewable", f"A message can't become {status}", 409)
        await s.execute(
            update(OutboundMessage).where(OutboundMessage.id == subject_id).values(**values)
        )


# 4.1: `outbound_messages.required_role` → who may decide. A final notice needs a
# controller (or the tenant admin, when the tenant gave its admin a limit row).
FINAL_NOTICE_ROLES = frozenset({Role.CONTROLLER, Role.TENANT_ADMIN})


def message_roles(required_role: str | None) -> frozenset[Role] | None:
    return FINAL_NOTICE_ROLES if required_role == Role.CONTROLLER.value else None


def role_refusal(role: Role, roles: frozenset[Role] | None) -> ApprovalError | None:
    """403 when this role may not decide on the item at all (a final notice, 4.1). Used by
    the engine and by the screens (the same sentence), never only by a screen."""
    if roles is None or role in roles:
        return None
    return ApprovalError(
        "final-notice-needs-controller",
        "A final notice needs a controller's approval",
        403,
        detail=f"{role.value} may approve the earlier reminders, not the final notice.",
    )


SUBJECTS: dict[ApprovalSubject, Subject] = {
    ApprovalSubject.PAYMENT_PROPOSAL: PaymentProposal(),
    ApprovalSubject.CREDIT_NOTE: DisputeDecision(),
    ApprovalSubject.OUTBOUND_MESSAGE: OutboundMessageSubject(),
}


# ------------------------------------------------------------------ limits
async def limit_for(s: AsyncSession, role: Role, action: ActionType) -> ApprovalLimit | None:
    return (
        await s.execute(
            select(ApprovalLimit).where(
                ApprovalLimit.role == role, ApprovalLimit.action_type == action
            )
        )
    ).scalar_one_or_none()


async def lowest_role_covering(s: AsyncSession, action: ActionType, amount: Decimal) -> Role | None:
    """The role with the smallest limit that still covers `amount` (who to ask next)."""
    return (
        await s.execute(
            select(ApprovalLimit.role)
            .where(ApprovalLimit.action_type == action, ApprovalLimit.max_amount >= amount)
            .order_by(ApprovalLimit.max_amount)
            .limit(1)
        )
    ).scalar_one_or_none()


async def dual_approval_above(s: AsyncSession, action: ActionType) -> Decimal | None:
    """The tenant's dual-approval amount for `action` (3.7b), or None when the rule is off."""
    return (
        await s.execute(
            select(DualApprovalRule.above_amount).where(DualApprovalRule.action_type == action)
        )
    ).scalar_one_or_none()


async def strict_dual_approval(s: AsyncSession) -> bool:
    """The tenant's strict flag (rule 6). RLS on `tenants`: the only row is the caller's."""
    return bool(await s.scalar(select(Tenant.dual_approval_strict)))


async def strict_dual_refusal(
    s: AsyncSession,
    role: Role,
    limit: ApprovalLimit | None,
    action: ActionType,
    amount: Decimal | None,
) -> ApprovalError | None:
    """Would rule 6 refuse a *first* approval of `amount` by this role? None = no.

    Used by `approve` (the real guard) and by the detail endpoints, so the screen can show
    the Approve button disabled with the same reason instead of letting the person click
    into a 403. Not refused: no amount; no dual rule or at/below its amount; within my
    limit; above every limit (that path makes a manual task, rule 4); strict off; and a role
    with no limit at all (refused earlier, `no-approval-right`)."""
    if amount is None or limit is None:
        return None
    if limit.max_amount is not None and amount <= limit.max_amount:
        return None
    above = await dual_approval_above(s, action)
    if above is None or amount <= above:
        return None
    if await lowest_role_covering(s, action, amount) is None:
        return None
    if not await strict_dual_approval(s):
        return None
    return ApprovalError(
        "not-authorised-for-dual-approval",
        f"Above {_aed(above)} this company needs two people who can each approve this amount",
        403,
        detail=(
            f"{_aed(amount)} > {_aed(limit.max_amount)} for {role.value}. Someone whose own"
            " limit covers it must give the first approval."
        ),
    )


async def highest_limit(s: AsyncSession, action: ActionType) -> Decimal | None:
    """The largest limit any role has for `action` (None = no role has an amount limit)."""
    return await s.scalar(
        select(func.max(ApprovalLimit.max_amount)).where(ApprovalLimit.action_type == action)
    )


@dataclass(frozen=True, slots=True)
class ApproveView:
    """What my Approve click would do, read-only, for the detail screens (3.7b follow-up).

    `blocked_reason`: the engine would refuse it (403), one sentence. `above_every_limit`:
    the engine would turn it into a manual ERP task (rule 4), so the screen says "Hand over
    to the ERP" instead of "Approve"; `highest_limit` is then the tenant's top limit."""

    blocked_reason: str | None = None
    above_every_limit: bool = False
    highest_limit: Decimal | None = None


async def approve_view(
    s: AsyncSession, role: Role, action: ActionType, amount: Decimal | None, *, final_step: bool
) -> ApproveView:
    """The same branches as `approve`, in the same order, without locking or writing:
    within my limit → nothing to say; above every limit → the manual-task path (checked
    before the other refusals, as in `approve`); at step 2 over my limit → rule 4's refusal;
    at step 1 → rule 6 (`strict_dual_refusal`). `final_step` = the item already has its
    step 1. Maker-checker and "I gave step 1" are the callers' (they know the item)."""
    if amount is None:
        return ApproveView()
    limit = await limit_for(s, role, action)
    if limit is None:  # no right at all: refused with `no-approval-right` before anything
        return ApproveView()
    if limit.max_amount is not None and amount <= limit.max_amount:
        return ApproveView()
    if await lowest_role_covering(s, action, amount) is None:
        return ApproveView(above_every_limit=True, highest_limit=await highest_limit(s, action))
    if final_step:
        return ApproveView(
            blocked_reason=(
                f"This needs a final approval from someone whose limit covers {_money(amount)};"
                f" your limit is {_money(limit.max_amount)} ({role.value})."
            )
        )
    refusal = await strict_dual_refusal(s, role, limit, action, amount)
    return ApproveView(None if refusal is None else f"{refusal.title}. {refusal.detail}")


def _money(amount: Decimal | None) -> str:
    """The way the screen writes money ("AED 200,000.00")."""
    return "no amount" if amount is None else f"AED {amount:,.2f}"


async def seed_default_limits(s: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Give a new tenant the section 5.1 defaults (called when a tenant is created)."""
    s.add_all(
        ApprovalLimit(tenant_id=tenant_id, role=role, action_type=action, max_amount=amount)
        for role, action, amount in DEFAULT_LIMITS
    )
    await s.flush()


def _aed(amount: Decimal | None) -> str:
    return "no amount" if amount is None else f"{amount:,.2f} AED"


# ------------------------------------------------------------------ the algorithm
async def _prepare(
    s: AsyncSession, who: Approver, subject_type: ApprovalSubject, subject_id: uuid.UUID
) -> tuple[Subject, Locked, ApprovalLimit, Sequence[Approval]]:
    """The checks shared by approve and reject, in this order."""
    subject = SUBJECTS.get(subject_type)
    if subject is None:
        raise ApprovalError("not-found", f"Nothing to approve of type {subject_type.value}", 404)
    locked = await subject.lock(s, subject_id)  # FOR UPDATE: one decision at a time
    if locked is None:
        raise ApprovalError("not-found", "No such item", 404)
    if locked.status not in REVIEWABLE:
        raise ApprovalError(
            "not-reviewable",
            "This item is not waiting for a decision",
            409,
            detail=f"Its status is {locked.status}.",
        )
    refusal = role_refusal(who.role, locked.roles)
    if refusal is not None:
        raise refusal
    limit = await limit_for(s, who.role, subject.action_type)
    if limit is None:
        raise ApprovalError(
            "no-approval-right",
            "Your role can't decide on this",
            403,
            detail=f"{who.role.value} has no approval limit for {subject.action_type.value}.",
        )
    prior = (
        (
            await s.execute(
                select(Approval)
                .where(Approval.subject_type == subject_type, Approval.subject_id == subject_id)
                .order_by(Approval.step)
            )
        )
        .scalars()
        .all()
    )
    if locked.status == AWAITING and any(p.user_id == who.user_id for p in prior):
        raise ApprovalError(
            "maker-checker",
            "A second person must make the final decision",
            403,
            detail="You gave the first approval for this item.",
        )
    if any(p.user_id == who.user_id for p in prior):
        raise ApprovalError("already-decided", "You already decided on this item", 409)
    return subject, locked, limit, prior


async def _record(
    s: AsyncSession,
    who: Approver,
    subject: Subject,
    subject_id: uuid.UUID,
    locked: Locked,
    *,
    decision: Decision,
    step: int,
    is_final: bool,
    needs_role: Role | None,
    comment: str | None,
    dual_approval: bool = False,
) -> uuid.UUID:
    row = Approval(
        tenant_id=who.tenant_id,
        subject_type=subject.subject_type,
        subject_id=subject_id,
        action_type=subject.action_type,
        amount=locked.amount,
        user_id=who.user_id,
        role=who.role,  # the role at decision time; a later role change can't rewrite it
        decision=decision,
        step=step,
        is_final=is_final,
        comment=comment,
    )
    s.add(row)
    await s.flush()
    facts = {
        "approval_id": str(row.id),
        "subject_type": subject.subject_type.value,
        "subject_id": str(subject_id),
        "decision": decision.value,
        "is_final": is_final,
        "step": step,
        "needs_role": None if needs_role is None else needs_role.value,
        "user_id": str(who.user_id),
        "role": who.role.value,
        "amount": None if locked.amount is None else f"{locked.amount:.2f}",
        "dual_approval": dual_approval,
    }
    await add_event(
        s,
        tenant_id=who.tenant_id,
        event_type="ar.approval.recorded",
        aggregate_type=subject.subject_type.value,
        aggregate_id=subject_id,
        payload=facts,
    )
    # e.g. payment_proposal.approved, payment_proposal.approved_step1, payment_proposal.rejected
    action = f"{subject.subject_type.value}.{decision.value}"
    await audit.append(
        s,
        tenant_id=who.tenant_id,
        actor_type=ActorType.USER,
        actor_id=who.user_id,
        action=action if is_final else f"{action}_step{step}",
        subject_type=subject.subject_type.value,
        subject_id=subject_id,
        details=facts | {"comment": comment},
    )
    return row.id


async def approve(
    s: AsyncSession,
    who: Approver,
    subject_type: ApprovalSubject,
    subject_id: uuid.UUID,
    comment: str | None = None,
) -> Result:
    subject, locked, limit, _ = await _prepare(s, who, subject_type, subject_id)
    if locked.maker == who.user_id:  # a person can't check their own manual match
        raise ApprovalError(
            "maker-checker",
            "A second person must approve this",
            403,
            # 3.9: the outbound message's maker is its editor, not a matcher.
            detail="You edited this message yourself."
            if subject_type is ApprovalSubject.OUTBOUND_MESSAGE
            else "You made this match yourself.",
        )
    amount = locked.amount
    step = 2 if locked.status == AWAITING else 1

    def result(outcome: Outcome, **kw: Any) -> Result:
        return Result(outcome, subject.subject_type, subject_id, amount, **kw)

    within_mine = amount is None or (limit.max_amount is not None and amount <= limit.max_amount)
    # 0. The tenant's four-eyes rule (3.7b), read now (decision time): above its amount, a
    #    first approval is never final, whatever the approver's limit.
    above = None if amount is None else await dual_approval_above(s, subject.action_type)
    two_people = step == 1 and above is not None and amount is not None and amount > above

    # 1. Within my limit (or an action with no amount, like an email): final.
    if amount is None or (within_mine and not two_people):
        approval_id = await _record(
            s,
            who,
            subject,
            subject_id,
            locked,
            decision=Decision.APPROVED,
            step=step,
            is_final=True,
            needs_role=None,
            comment=comment,
        )
        await subject.set_status(s, subject_id, AllocationStatus.APPROVED.value, who.user_id)
        return result(Outcome.APPROVED, approval_id=approval_id, step=step, is_final=True)

    # 2. Above every limit in the tenant: not approvable here at all.
    next_role = await lowest_role_covering(s, subject.action_type, amount)
    if next_role is None:
        task_id = await _manual_action_task(s, who, subject, subject_id, locked)
        await subject.set_status(s, subject_id, AllocationStatus.NEEDS_MANUAL_ACTION.value, None)
        return result(Outcome.NEEDS_MANUAL_ACTION, task_id=task_id)

    # 3a. Strict dual approval (rule 6): above the dual amount, a first approval from
    #     someone over their own limit is refused, and nothing is recorded.
    if two_people and not within_mine:
        refusal = await strict_dual_refusal(s, who.role, limit, subject.action_type, amount)
        if refusal is not None:
            raise refusal

    # 3. Over my limit, within someone's (or above the dual-approval amount): step 1 of 2.
    if locked.status == PENDING:
        approval_id = await _record(
            s,
            who,
            subject,
            subject_id,
            locked,
            decision=Decision.APPROVED,
            step=1,
            is_final=False,
            needs_role=next_role,
            comment=comment,
            dual_approval=two_people and within_mine,
        )
        await subject.set_status(s, subject_id, AWAITING, None)
        return result(
            Outcome.AWAITING_CONTROLLER,
            approval_id=approval_id,
            step=1,
            needs_role=next_role,
            dual_approval=two_people and within_mine,
        )

    # 4. Already step 2, and over my limit too: two small limits never add up to a big one.
    raise ApprovalError(
        "approval-limit",
        "Amount above your approval limit",
        403,
        detail=f"{_aed(amount)} > {_aed(limit.max_amount)} for {who.role.value}",
    )


async def reject(
    s: AsyncSession,
    who: Approver,
    subject_type: ApprovalSubject,
    subject_id: uuid.UUID,
    comment: str | None = None,
) -> Result:
    """Rejecting moves no money, so anyone with a limit for the action may reject at step 1.
    At step 2 only someone whose limit covers the amount may: the item is waiting for them."""
    subject, locked, limit, _ = await _prepare(s, who, subject_type, subject_id)
    # No maker check here: rejecting moves no money, so the maker may withdraw their own match.
    amount = locked.amount
    if (
        locked.status == AWAITING
        and amount is not None
        and limit.max_amount is not None
        and amount > limit.max_amount
    ):
        raise ApprovalError(
            "approval-limit",
            "Amount above your approval limit",
            403,
            detail=f"{_aed(amount)} > {_aed(limit.max_amount)} for {who.role.value}",
        )
    step = 2 if locked.status == AWAITING else 1
    approval_id = await _record(
        s,
        who,
        subject,
        subject_id,
        locked,
        decision=Decision.REJECTED,
        step=step,
        is_final=True,
        needs_role=None,
        comment=comment,
    )
    await subject.set_status(s, subject_id, AllocationStatus.REJECTED.value, None)
    return Result(
        Outcome.REJECTED,
        subject.subject_type,
        subject_id,
        amount,
        approval_id=approval_id,
        step=step,
        is_final=True,
    )


async def _manual_action_task(
    s: AsyncSession, who: Approver, subject: Subject, subject_id: uuid.UUID, locked: Locked
) -> uuid.UUID:
    task = ArTask(
        tenant_id=who.tenant_id,
        kind=ArTaskKind.MANUAL_ACTION,
        # One invoice: link it. Several: the details list them all.
        invoice_id=locked.invoice_ids[0] if len(locked.invoice_ids) == 1 else None,
        title=f"Handle in the ERP: {_aed(locked.amount)} is above every approval limit",
        details={
            "subject_type": subject.subject_type.value,
            "subject_id": str(subject_id),
            "amount": None if locked.amount is None else f"{locked.amount:.2f}",
            "invoice_ids": [str(i) for i in locked.invoice_ids],
            "raised_by": str(who.user_id),
        },
        assignee_role=Role.CONTROLLER,
    )
    s.add(task)
    await s.flush()
    # 5.1 (outbox review): the subject leaves the approval queue for good here, so the change
    # is announced like every other outcome of the engine (ADR-006), in the same transaction.
    # No approval row exists for it, hence its own event type rather than `ar.approval.recorded`.
    await add_event(
        s,
        tenant_id=who.tenant_id,
        event_type="ar.approval.needs_manual_action",
        aggregate_type=subject.subject_type.value,
        aggregate_id=subject_id,
        payload={
            "subject_type": subject.subject_type.value,
            "subject_id": str(subject_id),
            "task_id": str(task.id),
            "amount": task.details["amount"],
            "invoice_ids": task.details["invoice_ids"],
            "raised_by": str(who.user_id),
            "role": who.role.value,
        },
    )
    await audit.append(
        s,
        tenant_id=who.tenant_id,
        actor_type=ActorType.USER,
        actor_id=who.user_id,
        action=f"{subject.subject_type.value}.needs_manual_action",
        subject_type=subject.subject_type.value,
        subject_id=subject_id,
        details={"task_id": str(task.id), **task.details},
    )
    return task.id
