"""Strict dual approval (3.7b follow-up): `strict_dual_refusal`, the one check that both the
approve endpoint (the real guard) and the detail endpoints (the disabled button) use.

The database reads are replaced by fixed answers; the HTTP path is in
tests/integration/test_settings.py and test_credit_note_saga.py.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest

from cashflow.api import openapi_export
from cashflow.auth import approvals
from cashflow.db.enums import ActionType, Role
from cashflow.db.models.access import ApprovalLimit

PAY = ActionType.PAYMENT_ALLOCATION


def _limit(amount: str | None) -> ApprovalLimit:
    return ApprovalLimit(
        tenant_id=uuid.uuid4(),
        role=Role.TENANT_ADMIN,
        action_type=PAY,
        max_amount=None if amount is None else Decimal(amount),
    )


@pytest.fixture
def tenant(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Dual amount AED 20,000, controllers cover up to AED 250,000, strict ON."""
    state: dict[str, Any] = {
        "above": Decimal("20000.00"),
        "top": Decimal("250000.00"),
        "strict": True,
    }

    async def above(_s: Any, _a: ActionType) -> Decimal | None:
        return state["above"]  # type: ignore[no-any-return]

    async def covering(_s: Any, _a: ActionType, amount: Decimal) -> Role | None:
        return Role.CONTROLLER if amount <= state["top"] else None

    async def strict(_s: Any) -> bool:
        return state["strict"]  # type: ignore[no-any-return]

    monkeypatch.setattr(approvals, "dual_approval_above", above)
    monkeypatch.setattr(approvals, "lowest_role_covering", covering)
    monkeypatch.setattr(approvals, "strict_dual_approval", strict)
    return state


async def _refusal(amount: str | None, limit: str | None = "10000.00") -> str | None:
    lim = _limit(limit) if limit != "none-row" else None
    err = await approvals.strict_dual_refusal(
        None,  # type: ignore[arg-type]
        Role.TENANT_ADMIN,
        lim,
        PAY,
        None if amount is None else Decimal(amount),
    )
    return None if err is None else f"{err.status} {err.slug}"


async def test_over_my_limit_and_above_the_dual_amount_is_refused(tenant: dict[str, Any]) -> None:
    assert await _refusal("200000.00") == "403 not-authorised-for-dual-approval"


async def test_the_message_names_both_amounts(tenant: dict[str, Any]) -> None:
    err = await approvals.strict_dual_refusal(
        None,  # type: ignore[arg-type]
        Role.TENANT_ADMIN,
        _limit("10000.00"),
        PAY,
        Decimal("200000.00"),
    )
    assert err is not None
    assert err.title == (
        "Above 20,000.00 AED this company needs two people who can each approve this amount"
    )
    assert err.detail is not None and err.detail.startswith(
        "200,000.00 AED > 10,000.00 AED for tenant_admin."
    )


@pytest.mark.parametrize(
    ("amount", "limit", "why"),
    [
        ("200000.00", "250000.00", "within my own limit"),
        ("20000.00", "10000.00", "exactly the dual amount is not above it"),
        ("15000.00", "10000.00", "below the dual amount: plain step 1"),
        ("300000.00", "10000.00", "above every limit: a manual task, not a refusal"),
        (None, "10000.00", "no amount (an email)"),
        ("200000.00", "none-row", "no limit row: refused earlier as no-approval-right"),
    ],
)
async def test_not_refused(
    tenant: dict[str, Any], amount: str | None, limit: str, why: str
) -> None:
    assert await _refusal(amount, limit) is None, why


async def test_strict_off_or_no_dual_rule_changes_nothing(tenant: dict[str, Any]) -> None:
    tenant["strict"] = False
    assert await _refusal("200000.00") is None
    tenant["strict"], tenant["above"] = True, None
    assert await _refusal("200000.00") is None


def test_the_detail_shapes_expose_the_button_state() -> None:
    """The web app reads these fields to hide or disable Approve, or to offer "Hand over to
    the ERP" instead (LineDetail.tsx)."""
    schemas = openapi_export.build()["components"]["schemas"]
    for name in ("BankLineDetail", "DisputeDetail"):
        props = schemas[name]["properties"]
        assert props["approved_step1_by_me"]["type"] == "boolean", name
        assert "approve_blocked_reason" in props, name
        assert props["above_every_limit"]["type"] == "boolean", name
        assert "highest_approval_limit" in props, name
    assert schemas["DualApprovalOut"]["properties"]["strict"]["type"] == "boolean"


# ------------------------------------------------------------------ approve_view (the button)
async def _view(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch, amount: str, *, final_step: bool
) -> approvals.ApproveView:
    """An analyst with AED 25,000; the tenant's top limit is `tenant["top"]`."""

    async def limit_for(_s: Any, _r: Role, _a: ActionType) -> ApprovalLimit:
        return _limit("25000.00")

    async def highest(_s: Any, _a: ActionType) -> Decimal | None:
        return tenant["top"]  # type: ignore[no-any-return]

    monkeypatch.setattr(approvals, "limit_for", limit_for)
    monkeypatch.setattr(approvals, "highest_limit", highest)
    return await approvals.approve_view(
        None,  # type: ignore[arg-type]
        Role.ANALYST,
        PAY,
        Decimal(amount),
        final_step=final_step,
    )


async def test_view_within_my_limit_says_nothing(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for final_step in (False, True):
        assert await _view(tenant, monkeypatch, "25000.00", final_step=final_step) == (
            approvals.ApproveView()
        )


async def test_view_final_step_over_my_limit_gives_the_reason(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    view = await _view(tenant, monkeypatch, "200000.00", final_step=True)
    assert view.blocked_reason == (
        "This needs a final approval from someone whose limit covers AED 200,000.00;"
        " your limit is AED 25,000.00 (analyst)."
    )
    assert view.above_every_limit is False


async def test_view_above_every_limit_wins_over_the_refusals(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in `approve`: rule 4 (manual task) is checked before rule 6 and the step-2 refusal."""
    for final_step in (False, True):
        view = await _view(tenant, monkeypatch, "746640.00", final_step=final_step)
        assert view == approvals.ApproveView(
            above_every_limit=True, highest_limit=Decimal("250000.00")
        )


async def test_view_first_step_uses_the_strict_rule(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    view = await _view(tenant, monkeypatch, "200000.00", final_step=False)
    assert view.blocked_reason is not None
    assert view.blocked_reason.startswith("Above 20,000.00 AED this company needs two people")
    tenant["strict"] = False
    assert await _view(tenant, monkeypatch, "200000.00", final_step=False) == (
        approvals.ApproveView()
    )
