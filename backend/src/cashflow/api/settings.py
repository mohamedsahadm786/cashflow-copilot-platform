"""The rest of the tenant settings tab (phase 3.7b): dual approval and the email caps.

GET /api/v1/settings/dual-approval   controller, tenant_admin (like the limits: who decides
                                     needs to know when a second person is required)
PUT /api/v1/settings/dual-approval   tenant_admin: replaces the tenant's rules and, when
                                     given, sets `strict` (3.7b follow-up, default ON)
GET /api/v1/settings/email-caps      tenant_admin
PUT /api/v1/settings/email-caps      tenant_admin
GET /api/v1/settings/sales-hold      tenant_admin (4.0: the sales-hold rule's two values)
PUT /api/v1/settings/sales-hold      tenant_admin
GET /api/v1/settings/dunning         controller, tenant_admin (4.1: the reminder cadence)
PUT /api/v1/settings/dunning         tenant_admin
GET /api/v1/settings/invoice-numbers tenant_admin (P2-17: the invoice number format, where it
                                     came from, up to 3 of the tenant's numbers that fit it)
PUT /api/v1/settings/invoice-numbers tenant_admin: sets it, source `admin` (a sync never
                                     replaces it again)

The approval limits are in `api/approvals.py` and the bank accounts in `api/bank_accounts.py`;
the screen puts the four side by side. Every write requires `manage_tenant` here, in the
API: the UI hiding the tab is only a convenience (BLUEPRINT 7 rule 4). Each change writes one
audit row with the values before and after, in the same transaction.

Ranges (approved by the user, 28 Nov 2026), also held by CHECK constraints (migration 0018):
- dual approval: per money action, an amount > 0 and at most AED 100,000,000, 2 decimals;
  no rule = off. A message has no amount, so it can't have one.
- `strict` (one flag per tenant, migration 0019): above the dual amount both approvers must be
  within their own limit. Omitted in a PUT = left as it is, so a client that only edits the
  amounts can't switch it off by accident.
- `daily_contact_email_cap` 1-10 per address per day; `daily_email_cap` 1-5,000 per tenant
  per day. Not 0: a cap of 0 would block every email silently.
- sales hold (4.0, approved 29 Nov 2026): `min_amount` AED > 0 and at most 100,000,000 with
  2 decimals (default 100,000.00); `window_days` 1-365 (default 90). Applied at the next
  evaluation (after the next CRM sync, or the daily review).
- dunning (4.1, approved 30 Nov 2026): friendly 1, firm 15, final notice 30, stop and call 45
  days after the due date by default; each 1-120, strictly increasing (422 otherwise; a
  CHECK too); `pre_due` (3 days before the due date) default off. Read at each case's next
  evaluation.
- invoice number format (P2-17): a regular expression for one whole number, at most 100
  characters, no lookarounds or backreferences, not fitting the empty text, letters in
  capitals (`cashflow.invoices.numbering.pattern_problem`; 422 with the reason). A leading `^`
  and trailing `$` are dropped. Used from the next bank line or email on; a sync never
  overwrites it.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cashflow.api.approvals import MAX_SETTING_AMOUNT
from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.audit import log as audit
from cashflow.auth.approvals import strict_dual_approval
from cashflow.auth.permissions import Permission
from cashflow.collections.cadence import DAY_MAX, DAY_MIN, Cadence
from cashflow.collections.case import load_cadence
from cashflow.db.enums import ActionType, ActorType
from cashflow.db.models.access import DualApprovalRule, Tenant
from cashflow.db.models.customers import Invoice
from cashflow.invoices.numbering import clean_pattern, compile_invoice_pattern, pattern_problem

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])
Admin = Annotated[Principal, Depends(require(Permission.MANAGE_TENANT))]
LimitReader = Annotated[Principal, Depends(require(Permission.READ_LIMITS))]


# ------------------------------------------------------------------ dual approval
class DualApprovalItem(BaseModel):
    action_type: ActionType
    above_amount: Decimal = Field(gt=0, le=MAX_SETTING_AMOUNT, max_digits=18, decimal_places=2)

    @model_validator(mode="after")
    def _money_action(self) -> DualApprovalItem:
        if self.action_type is ActionType.OUTBOUND_MESSAGE:
            raise ValueError("outbound messages have no amount: dual approval needs one")
        return self


class DualApprovalBody(BaseModel):
    rules: list[DualApprovalItem] = Field(max_length=2)
    # Both approvers must be within their own limit above the dual amount. None = unchanged.
    strict: bool | None = None

    @model_validator(mode="after")
    def _one_per_action(self) -> DualApprovalBody:
        actions = [r.action_type for r in self.rules]
        if len(actions) != len(set(actions)):
            raise ValueError("each action_type may appear only once")
        return self


class DualApprovalRow(BaseModel):
    action_type: str
    above_amount: str  # "20000.00"


class DualApprovalOut(BaseModel):
    rules: list[DualApprovalRow]  # an action not listed: one approval within a limit is enough
    strict: bool  # above the dual amount, both approvers must be within their own limit


async def _dual_rules(session: AsyncSession) -> DualApprovalOut:
    rows = (
        (await session.execute(select(DualApprovalRule).order_by(DualApprovalRule.action_type)))
        .scalars()
        .all()
    )
    return DualApprovalOut(
        rules=[
            DualApprovalRow(action_type=r.action_type.value, above_amount=f"{r.above_amount:.2f}")
            for r in rows
        ],
        strict=await strict_dual_approval(session),
    )


@router.get("/dual-approval", response_model=DualApprovalOut)
async def get_dual_approval(_: LimitReader, session: TenantSession) -> DualApprovalOut:
    return await _dual_rules(session)


@router.put("/dual-approval", response_model=DualApprovalOut)
async def put_dual_approval(
    body: DualApprovalBody, principal: Admin, session: TenantSession
) -> DualApprovalOut:
    """Replace the tenant's rules in one transaction (an empty list turns the rule off), and
    set `strict` when given. Applies to the next decision, also on items already waiting
    (decision time); a step 1 recorded before strict was switched on stays recorded."""
    before = await _dual_rules(session)
    if body.strict is not None:
        # The caller's own row (RLS on `tenants` would hide any other one anyway).
        await session.execute(
            update(Tenant)
            .where(Tenant.id == principal.tenant_id)
            .values(dual_approval_strict=body.strict)
        )
    await session.execute(delete(DualApprovalRule))  # RLS: only this tenant's rows
    session.add_all(
        DualApprovalRule(
            tenant_id=principal.tenant_id, action_type=r.action_type, above_amount=r.above_amount
        )
        for r in body.rules
    )
    await session.flush()
    after = await _dual_rules(session)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="dual_approval.replaced",
        subject_type="dual_approval_rules",
        details={"before": before.model_dump(), "after": after.model_dump()},
    )
    return after


# ------------------------------------------------------------------ email caps
class EmailCaps(BaseModel):
    """Outbound email caps per day, in the tenant's time zone (defence layer 6, 3.7)."""

    daily_contact_email_cap: int = Field(ge=1, le=10)  # to one address
    daily_email_cap: int = Field(ge=1, le=5000)  # the whole tenant


async def _tenant(session: AsyncSession) -> Tenant:
    # RLS on `tenants`: the only row visible is the caller's own tenant.
    return (await session.execute(select(Tenant).with_for_update())).scalar_one()


def _caps(t: Tenant) -> EmailCaps:
    return EmailCaps(
        daily_contact_email_cap=t.daily_contact_email_cap, daily_email_cap=t.daily_email_cap
    )


@router.get("/email-caps", response_model=EmailCaps)
async def get_email_caps(_: Admin, session: TenantSession) -> EmailCaps:
    return _caps(await _tenant(session))


@router.put("/email-caps", response_model=EmailCaps)
async def put_email_caps(body: EmailCaps, principal: Admin, session: TenantSession) -> EmailCaps:
    """The next send is counted against the new caps (they are read in the sending
    transaction, `cashflow.mail.outbound`)."""
    t = await _tenant(session)
    before = _caps(t)
    t.daily_contact_email_cap = body.daily_contact_email_cap
    t.daily_email_cap = body.daily_email_cap
    await session.flush()
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="email_caps.changed",
        subject_type="tenant",
        subject_id=principal.tenant_id,
        details={"before": before.model_dump(), "after": body.model_dump()},
    )
    return body


# ------------------------------------------------------------------ sales hold (4.0)
class SalesHoldSettings(BaseModel):
    """An open CRM deal of at least `min_amount` AED closing within `window_days` of today
    (UAE date) puts its customer on a sales hold (`cashflow.crm.holds`)."""

    min_amount: Decimal = Field(gt=0, le=MAX_SETTING_AMOUNT, max_digits=18, decimal_places=2)
    window_days: int = Field(ge=1, le=365)


class SalesHoldSettingsOut(BaseModel):
    min_amount: str  # "100000.00"
    window_days: int


async def _hold_settings(session: AsyncSession) -> SalesHoldSettingsOut:
    row = (
        await session.execute(
            select(Tenant.sales_hold_min_amount, Tenant.sales_hold_window_days).with_for_update()
        )
    ).one()
    return SalesHoldSettingsOut(
        min_amount=f"{row.sales_hold_min_amount:.2f}", window_days=row.sales_hold_window_days
    )


@router.get("/sales-hold", response_model=SalesHoldSettingsOut)
async def get_sales_hold(_: Admin, session: TenantSession) -> SalesHoldSettingsOut:
    return await _hold_settings(session)


@router.put("/sales-hold", response_model=SalesHoldSettingsOut)
async def put_sales_hold(
    body: SalesHoldSettings, principal: Admin, session: TenantSession
) -> SalesHoldSettingsOut:
    before = await _hold_settings(session)
    await session.execute(
        update(Tenant)
        .where(Tenant.id == principal.tenant_id)
        .values(sales_hold_min_amount=body.min_amount, sales_hold_window_days=body.window_days)
    )
    after = await _hold_settings(session)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="sales_hold_settings.changed",
        subject_type="tenant",
        subject_id=principal.tenant_id,
        details={"before": before.model_dump(), "after": after.model_dump()},
    )
    return after


# ------------------------------------------------------------------ dunning cadence (4.1)
class DunningSettings(BaseModel):
    """The reminder days after the due date (friendly, firm, final notice, stop and call),
    each 1-120 and strictly increasing, and the pre-due reminder switch (3 days before the
    due date; default off). Approved 30 Nov 2026; a database CHECK holds the same rule."""

    friendly_day: int = Field(ge=DAY_MIN, le=DAY_MAX)
    firm_day: int = Field(ge=DAY_MIN, le=DAY_MAX)
    final_day: int = Field(ge=DAY_MIN, le=DAY_MAX)
    stop_day: int = Field(ge=DAY_MIN, le=DAY_MAX)
    pre_due: bool = False

    @model_validator(mode="after")
    def _increasing(self) -> DunningSettings:
        problems = Cadence(
            self.friendly_day, self.firm_day, self.final_day, self.stop_day, self.pre_due
        ).problems()
        if problems:
            raise ValueError("; ".join(problems))
        return self


async def _dunning(session: AsyncSession) -> DunningSettings:
    c = await load_cadence(session)
    return DunningSettings(
        friendly_day=c.friendly_day,
        firm_day=c.firm_day,
        final_day=c.final_day,
        stop_day=c.stop_day,
        pre_due=c.pre_due,
    )


@router.get("/dunning", response_model=DunningSettings)
async def get_dunning(_: LimitReader, session: TenantSession) -> DunningSettings:
    return await _dunning(session)


@router.put("/dunning", response_model=DunningSettings)
async def put_dunning(
    body: DunningSettings, principal: Admin, session: TenantSession
) -> DunningSettings:
    before = await _dunning(session)
    await session.execute(
        update(Tenant)
        .where(Tenant.id == principal.tenant_id)
        .values(
            dunning_friendly_day=body.friendly_day,
            dunning_firm_day=body.firm_day,
            dunning_final_day=body.final_day,
            dunning_stop_day=body.stop_day,
            dunning_pre_due=body.pre_due,
        )
    )
    after = await _dunning(session)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="dunning_settings.changed",
        subject_type="tenant",
        subject_id=principal.tenant_id,
        details={"before": before.model_dump(), "after": after.model_dump()},
    )
    return after


# ------------------------------------------------------------------ invoice numbers (P2-17)
EXAMPLES = 3
EXAMPLE_SCAN = 200  # the latest invoices looked at for examples


class InvoiceNumberFormat(BaseModel):
    """A tenant admin's invoice number format (checked by `pattern_problem`, 422 with why)."""

    pattern: str = Field(min_length=1, max_length=200)

    @field_validator("pattern")
    @classmethod
    def _cleaned(cls, value: str) -> str:
        return clean_pattern(value)


class InvoiceNumberFormatOut(BaseModel):
    pattern: str  # e.g. INV/\d{4}/\d{5}
    source: str  # "default" (shipped), "erp" (read from the synced invoices), "admin"
    examples: list[str]  # up to 3 of the tenant's own invoice numbers that fit it


async def _number_format(session: AsyncSession) -> InvoiceNumberFormatOut:
    row = (
        await session.execute(
            select(Tenant.invoice_number_pattern, Tenant.invoice_number_pattern_source)
        )
    ).one()
    numbers = await session.scalars(
        select(Invoice.number)
        .order_by(Invoice.issue_date.desc(), Invoice.number.desc())
        .limit(EXAMPLE_SCAN)
    )
    compiled = compile_invoice_pattern(row.invoice_number_pattern)
    examples = [n for n in numbers if compiled.fullmatch(n)][:EXAMPLES]
    return InvoiceNumberFormatOut(
        pattern=row.invoice_number_pattern,
        source=row.invoice_number_pattern_source,
        examples=examples,
    )


@router.get("/invoice-numbers", response_model=InvoiceNumberFormatOut)
async def get_invoice_numbers(_: Admin, session: TenantSession) -> InvoiceNumberFormatOut:
    return await _number_format(session)


@router.put("/invoice-numbers", response_model=InvoiceNumberFormatOut)
async def put_invoice_numbers(
    body: InvoiceNumberFormat, principal: Admin, session: TenantSession
) -> InvoiceNumberFormatOut:
    """Bank lines and emails read after this use the new format; what was matched or
    extracted before stays as it is."""
    problem = pattern_problem(body.pattern)
    if problem is not None:
        raise ProblemError("invalid-invoice-format", "Invoice number format refused", 422, problem)
    before = await _number_format(session)
    await session.execute(
        update(Tenant)
        .where(Tenant.id == principal.tenant_id)
        .values(invoice_number_pattern=body.pattern, invoice_number_pattern_source="admin")
    )
    after = await _number_format(session)
    await audit.append(
        session,
        tenant_id=principal.tenant_id,
        actor_type=ActorType.USER,
        actor_id=principal.user_id,
        action="invoice_number_pattern.changed",
        subject_type="tenant",
        subject_id=principal.tenant_id,
        details={
            "before": {"pattern": before.pattern, "source": before.source},
            "after": {"pattern": after.pattern, "source": after.source},
        },
    )
    return after
