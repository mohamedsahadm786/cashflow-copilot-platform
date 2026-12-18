"""Creating a company (6.6c, ADR-043): `POST /api/v1/platform/tenants`, platform_admin only.

One tenant transaction (the new tenant's own id is set first, so RLS's WITH CHECK accepts the
`tenants` row: a platform admin never needs BYPASSRLS):

1. the `tenants` row: name, slug (unique; lower case, 2-63 characters, not a reserved word),
   base currency, residency tier; every other setting takes the column defaults, which ARE the
   product defaults (BLUEPRINT 5.1: auto-apply 0.980, 500 e-mails a day / 3 per contact,
   USD 20 of AI a day, Asia/Dubai, dunning +1/+15/+30/+45 days, sales hold AED 100,000 within
   90 days, strict dual approval on, AI apps Claude Code + Claude.ai + ChatGPT);
2. the default approval limits (`seed_default_limits`, the demo's: analyst 25,000 / 5,000,
   controller 250,000 / 50,000, both may approve e-mails; tenant_admin none);
3. the first tenant_admin invited (`issue_invite`, by the platform user);
4. audit `tenant.created` in the tenant's own chain (actor type `platform`) + the platform
   audit log, and the outbox event `tenant.created` (ADR-006), all in the same transaction.

Then (after the commit) the tenant's Temporal schedules (`ensure_schedules`: the bank poll at
once; ERP / mail / CRM schedules appear when those are connected) and the invitation e-mail.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.auth.approvals import DEFAULT_LIMITS, seed_default_limits
from cashflow.db.enums import ActorType, ResidencyTier, Role
from cashflow.db.models.access import Tenant, User, UserInvite
from cashflow.events.outbox import add_event
from cashflow.onboarding.invites import InviteError, Issued, has_joined, issue_invite
from cashflow.platform.audit import platform_audit
from cashflow.tenancy.context import tenant_transaction

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
# Words a company code must not be: they read as our own pages or staff in a login form.
RESERVED_SLUGS = frozenset(
    {"admin", "api", "app", "assets", "invite", "login", "mcp", "oauth", "platform", "support",
     "www", "settings", "static", "system", "root", "test"}
)  # fmt: skip
CURRENCIES = ("AED", "USD", "EUR", "GBP", "SAR", "OMR", "QAR", "KWD", "BHD", "INR")
AGGREGATE = "tenant"


class CompanyError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def clean_slug(value: str) -> str:
    slug = value.strip().lower()
    if not SLUG.match(slug) or slug.endswith("-") or "--" in slug:
        raise CompanyError(
            "invalid-slug",
            "The company code: 2-63 lower-case letters, digits and single dashes, "
            "starting with a letter or digit",
        )
    if slug in RESERVED_SLUGS:
        raise CompanyError("reserved-slug", f"'{slug}' is reserved: choose another code")
    return slug


@dataclass(frozen=True, slots=True)
class NewCompany:
    name: str
    slug: str
    base_currency: str
    residency_tier: ResidencyTier
    admin_name: str
    admin_email: str


@dataclass(frozen=True, slots=True)
class Created:
    tenant_id: uuid.UUID
    slug: str
    name: str
    invite: Issued


async def create_company(
    sm: async_sessionmaker[AsyncSession],
    company: NewCompany,
    *,
    actor_id: uuid.UUID,
    invite_ttl: dt.timedelta,
    now: dt.datetime,
) -> Created:
    name = " ".join(company.name.split())
    if not 2 <= len(name) <= 200:
        raise CompanyError("invalid-name", "The company name: 2-200 characters")
    slug = clean_slug(company.slug)
    currency = company.base_currency.strip().upper()
    if currency not in CURRENCIES:
        raise CompanyError("invalid-currency", f"Currency: one of {', '.join(CURRENCIES)}")
    tid = uuid.uuid4()
    try:
        async with tenant_transaction(sm, tid) as s:
            s.add(
                Tenant(
                    id=tid,
                    slug=slug,
                    name=name,
                    base_currency=currency,
                    residency_tier=company.residency_tier,
                )
            )
            await s.flush()
            await seed_default_limits(s, tid)
            issued = await issue_invite(
                s,
                tid,
                email=company.admin_email,
                role=Role.TENANT_ADMIN,
                display_name=company.admin_name,
                inviter_type=ActorType.PLATFORM,
                inviter_id=actor_id,
                ttl=invite_ttl,
                now=now,
            )
            details = {
                "slug": slug,
                "name": name,
                "base_currency": currency,
                "residency_tier": company.residency_tier.value,
                "default_limits": [
                    {
                        "role": role.value,
                        "action_type": action.value,
                        "max_amount": None if amount is None else f"{amount:.2f}",
                    }
                    for role, action, amount in DEFAULT_LIMITS
                ],
            }
            await audit.append(
                s,
                tenant_id=tid,
                actor_type=ActorType.PLATFORM,
                actor_id=actor_id,
                action="tenant.created",
                subject_type="tenant",
                subject_id=tid,
                details=details,
            )
            await add_event(
                s,
                tenant_id=tid,
                event_type="tenant.created",
                aggregate_type=AGGREGATE,
                aggregate_id=tid,
                payload={
                    "tenant_id": str(tid),
                    "slug": slug,
                    "name": name,
                    "base_currency": currency,
                    "residency_tier": company.residency_tier.value,
                    "first_admin_user_id": str(issued.user_id),
                },
            )
            await platform_audit(
                s,
                actor_id=actor_id,
                action="tenant.created",
                subject_type="tenant",
                subject_id=tid,
                details={"slug": slug, "residency_tier": company.residency_tier.value},
            )
    except IntegrityError as exc:
        if "uq_tenants_slug" in str(exc.orig):
            raise CompanyError("slug-taken", f"The company code '{slug}' is taken", 409) from None
        raise
    except InviteError as exc:
        raise CompanyError(exc.code, exc.message, exc.status) from None
    return Created(tid, slug, name, issued)


async def resend_first_admin_invite(
    sm: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    invite_ttl: dt.timedelta,
    now: dt.datetime,
) -> tuple[str, str, Issued]:
    """A new link for the company's FIRST admin only, and only while that person has never
    signed in: a platform admin can't use this to invite themselves into a working company.
    Returns (company name, admin e-mail, the new invitation)."""
    async with tenant_transaction(sm, tenant_id) as s:
        tenant = await s.get(Tenant, tenant_id)
        if tenant is None:
            raise CompanyError("not-found", "No such company", 404)
        first = (
            await s.execute(
                select(User)
                .join(UserInvite, UserInvite.user_id == User.id)
                .where(UserInvite.invited_by_type == ActorType.PLATFORM)
                .order_by(UserInvite.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()
        if first is None:
            raise CompanyError("no-first-admin", "This company has no first-admin invitation", 409)
        if await has_joined(s, first):
            raise CompanyError(
                "admin-joined",
                "The first admin has joined: their own tenant admins invite people now",
                409,
            )
        issued = await issue_invite(
            s,
            tenant_id,
            email=first.email,
            role=Role.TENANT_ADMIN,
            display_name=None,
            inviter_type=ActorType.PLATFORM,
            inviter_id=actor_id,
            ttl=invite_ttl,
            now=now,
            resend=True,
        )
        await platform_audit(
            s,
            actor_id=actor_id,
            action="tenant.first_admin_invite_resent",
            subject_type="tenant",
            subject_id=tenant_id,
        )
        return tenant.name, first.email, issued
