"""A person's decision on a dispute's recommendation (phase 3.7; BLUEPRINT 7).

    done = await approve_dispute(session, who, dispute_id, modify=None, comment=None)
    done = await reject_dispute(session, who, dispute_id, comment=None)

Both run in the API's tenant transaction, on top of the 1.4b engine
(`cashflow.auth.approvals`, subject `credit_note`, `subject_id` = `disputes.decision_id`):
limits per role, two steps, maker-checker, one decision per person, above every limit → a
manual task. What this module adds:

1. **What is being approved.** The recommendation as it is, or the person's **modify**
   (another action and/or amount). Either way code checks it again, now: a credit
   (`full_credit` / `partial_credit`) needs a linked invoice and an amount ≤ the claimed
   amount (when the customer named one; `full_credit` = exactly it) and ≤ the invoice's
   open amount **today** (it may have changed since the agent ran); every other action has
   no amount. `escalate` can't be accepted as is: the agent is asking a person to choose.
   At step 2 the approver approves what step 1 approved (`decided_*`), unless they modify.
2. **What a final approval does**, in the same transaction:
   - a credit → dispute `approved` + a `credit_notes` row `requested` (the
     `CreditNoteSaga` creates it in the ERP);
   - `reject_claim` → `closed_no_action`, outcome `no_action` (nothing credited);
   - `request_evidence` → `awaiting_evidence` (open, visible, nothing credited).
3. **Reject** (the person rejects the recommendation) → `closed_no_action`, outcome
   `no_action`, through the engine.

Every outcome (final, step 1, manual task, reject) writes outbox **`ar.dispute.decided`**
(the signaller wakes the dispute's `DisputeTriage` with it) and audit `dispute.decided`, on
top of the engine's own `ar.approval.recorded` and `credit_note.*` audit rows.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.audit import log as audit
from cashflow.auth import approvals
from cashflow.auth.approvals import ApprovalError, Approver, Outcome, Result
from cashflow.db.enums import (
    ActorType,
    ApprovalSubject,
    CreditNoteStatus,
    DecidedAction,
    DisputeOutcome,
    DisputeStatus,
)
from cashflow.db.models.actions import CreditNote
from cashflow.db.models.customers import Invoice
from cashflow.db.models.search import Dispute
from cashflow.events.outbox import add_event

UAE = dt.timezone(dt.timedelta(hours=4))
CREDITS = frozenset({DecidedAction.FULL_CREDIT, DecidedAction.PARTIAL_CREDIT})
DECIDABLE = frozenset({DisputeStatus.RECOMMENDED, DisputeStatus.AWAITING_CONTROLLER})
CLAIM_WORDS = {
    "damaged_goods": "Damaged goods",
    "pricing_error": "Pricing error",
    "quantity_mismatch": "Quantity mismatch",
    "delivery_delay": "Delivery delay",
    "service_quality": "Service quality",
    "duplicate_billing": "Duplicate billing",
    "other": "Dispute",
}


@dataclass(frozen=True, slots=True)
class Modify:
    """The person's own decision instead of the recommendation's."""

    action: DecidedAction
    amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Decided:
    result: Result
    status: DisputeStatus
    action: DecidedAction | None
    amount: Decimal | None
    credit_note_id: uuid.UUID | None = None

    def as_json(self) -> dict[str, Any]:
        return self.result.as_json() | {
            "dispute_status": self.status.value,
            "action": None if self.action is None else self.action.value,
            "decided_amount": None if self.amount is None else f"{self.amount:.2f}",
            "credit_note_id": None if self.credit_note_id is None else str(self.credit_note_id),
        }


def check_decision(
    action: DecidedAction,
    amount: Decimal | None,
    *,
    claimed: Decimal | None,
    open_amount: Decimal | None,
) -> list[str]:
    """The checks a decision must pass (the agent's own checks, BLUEPRINT 13.4, re-run on
    today's numbers). An empty list = fine. `open_amount` None = no linked invoice."""
    if action not in CREDITS:
        return [] if amount is None else [f"{action.value} credits nothing: leave the amount out"]
    errors = []
    if open_amount is None:
        errors.append("a credit needs the dispute's invoice")
    if amount is None:
        return [*errors, f"{action.value} needs an amount"]
    if amount <= 0 or amount != amount.quantize(Decimal("0.01")):
        errors.append("the amount must be positive with at most 2 decimals")
    if claimed is not None:
        if amount > claimed:
            errors.append(f"{amount:.2f} is more than the claimed {claimed:.2f}")
        elif action is DecidedAction.FULL_CREDIT and amount != claimed:
            errors.append(f"a full credit is the claimed amount, {claimed:.2f}")
    if open_amount is not None and amount > open_amount:
        errors.append(f"{amount:.2f} is more than the invoice still owes ({open_amount:.2f})")
    return errors


async def _lock(s: AsyncSession, dispute_id: uuid.UUID) -> Dispute:
    d = (
        await s.execute(select(Dispute).where(Dispute.id == dispute_id).with_for_update())
    ).scalar_one_or_none()
    if d is None:
        raise ApprovalError("not-found", "No such dispute", 404)
    if d.status not in DECIDABLE:
        raise ApprovalError(
            "not-reviewable",
            "This dispute is not waiting for a decision",
            409,
            detail=f"Its status is {d.status.value}.",
        )
    return d


def _proposed(d: Dispute, modify: Modify | None) -> tuple[DecidedAction, Decimal | None]:
    if modify is not None:
        return modify.action, modify.amount
    if d.status is DisputeStatus.AWAITING_CONTROLLER and d.decided_action is not None:
        return d.decided_action, d.decided_amount  # what step 1 approved
    action = (d.recommendation or {}).get("action")
    if action not in {a.value for a in DecidedAction}:
        raise ApprovalError(
            "modify-required",
            "Choose what to do: the agent did not recommend an action",
            422,
            detail="The recommendation is to escalate; approve with modify: {action, amount}.",
        )
    return DecidedAction(action), d.recommended_amount


async def approve_dispute(
    s: AsyncSession,
    who: Approver,
    dispute_id: uuid.UUID,
    *,
    modify: Modify | None = None,
    comment: str | None = None,
) -> Decided:
    d = await _lock(s, dispute_id)
    action, amount = _proposed(d, modify)
    open_amount: Decimal | None = None
    if d.invoice_id is not None:
        open_amount = await s.scalar(
            select(Invoice.open_amount).where(Invoice.id == d.invoice_id).with_for_update()
        )
    errors = check_decision(action, amount, claimed=d.claimed_amount, open_amount=open_amount)
    if errors:
        raise ApprovalError(
            "invalid-decision", "This decision can't be approved", 422, "; ".join(errors)
        )
    d.decided_action, d.decided_amount = action, amount
    await s.flush()
    result = await approvals.approve(s, who, ApprovalSubject.CREDIT_NOTE, d.decision_id, comment)
    credit_note_id: uuid.UUID | None = None
    status = {
        Outcome.APPROVED: DisputeStatus.APPROVED,
        Outcome.AWAITING_CONTROLLER: DisputeStatus.AWAITING_CONTROLLER,
        Outcome.NEEDS_MANUAL_ACTION: DisputeStatus.NEEDS_MANUAL_ACTION,
        Outcome.REJECTED: DisputeStatus.CLOSED_NO_ACTION,
    }[result.outcome]
    if result.outcome is Outcome.APPROVED:
        status, credit_note_id = await _carry_out(s, who, d, action, amount)
    done = Decided(result, status, action, amount, credit_note_id)
    await _announce(s, who, d, done, comment)
    return done


async def reject_dispute(
    s: AsyncSession, who: Approver, dispute_id: uuid.UUID, *, comment: str | None = None
) -> Decided:
    d = await _lock(s, dispute_id)
    result = await approvals.reject(s, who, ApprovalSubject.CREDIT_NOTE, d.decision_id, comment)
    done = Decided(result, DisputeStatus.CLOSED_NO_ACTION, None, None)
    await _announce(s, who, d, done, comment)
    return done


async def _carry_out(
    s: AsyncSession, who: Approver, d: Dispute, action: DecidedAction, amount: Decimal | None
) -> tuple[DisputeStatus, uuid.UUID | None]:
    """The final approval's effect (the engine already set `approved`)."""
    if action in CREDITS:
        if amount is None or d.invoice_id is None:  # pragma: no cover - check_decision
            raise ApprovalError("invalid-decision", "A credit needs an amount and an invoice", 422)
        note = CreditNote(
            tenant_id=who.tenant_id,
            invoice_id=d.invoice_id,
            dispute_id=d.id,
            amount=amount,
            reason=f"{CLAIM_WORDS.get(d.claim_type.value, 'Dispute')}: dispute {d.ref}",
            status=CreditNoteStatus.REQUESTED,
            erp_ref=d.ref,
        )
        s.add(note)
        await s.flush()
        return DisputeStatus.APPROVED, note.id
    values: dict[str, Any] = {"updated_at": func.now()}
    if action is DecidedAction.REJECT_CLAIM:
        status = DisputeStatus.CLOSED_NO_ACTION
        values |= {"outcome": DisputeOutcome.NO_ACTION, "resolved_on": dt.datetime.now(UAE).date()}
    else:  # request_evidence: the dispute waits for the customer, still open
        status = DisputeStatus.AWAITING_EVIDENCE
    await s.execute(update(Dispute).where(Dispute.id == d.id).values(status=status, **values))
    return status, None


async def _announce(
    s: AsyncSession, who: Approver, d: Dispute, done: Decided, comment: str | None
) -> None:
    facts = {
        "dispute_id": str(d.id),
        "ref": d.ref,
        "decision_id": str(d.decision_id),
        "outcome": done.result.outcome.value,
        "status": done.status.value,
        "action": None if done.action is None else done.action.value,
        "amount": None if done.amount is None else f"{done.amount:.2f}",
        "credit_note_id": None if done.credit_note_id is None else str(done.credit_note_id),
        "needs_role": None if done.result.needs_role is None else done.result.needs_role.value,
    }
    await add_event(
        s,
        tenant_id=who.tenant_id,
        event_type="ar.dispute.decided",
        aggregate_type="dispute",
        aggregate_id=d.id,
        payload=facts,
    )
    recommended = (d.recommendation or {}).get("action")
    await audit.append(
        s,
        tenant_id=who.tenant_id,
        actor_type=ActorType.USER,
        actor_id=who.user_id,
        action="dispute.decided",
        subject_type="dispute",
        subject_id=d.id,
        details=facts
        | {
            "recommended_action": recommended,
            "modified": done.action is not None and done.action.value != recommended,
            "comment": comment,
        },
    )
