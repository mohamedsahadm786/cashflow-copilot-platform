"""What one email, or one dispute, cost in model calls: every `llm_usage` row (phase 3.10).

    make demo-cost TENANT=rimalcrest                    (the newest stored email)
    make demo-cost TENANT=rimalcrest EMAIL_ID=<uuid>
    make demo-cost TENANT=rimalcrest DISPUTE=D-2026-0001

**Read-only.** The rows are found by the workflow that made each call (every gateway call
stores `llm_usage.workflow_id`): the email's `EmailIngest` (`{t}:email:{c}:{message}`:
classify, extract, embed), its dispute's `DisputeTriage` (`{t}:dispute:{d}`: the agent's
turns and its `find_clause` lookups, the dispute's embedding) and `CreditNoteSaga`
(`{t}:creditnote:{d}`: the resolved dispute's embedding). Printed per call: when, step
(task), model, prompt@version, tokens in / out / cache read / cache write, cost, mode
(`live` / `replay` / `record`) and status; then the total. No email or prompt text: the
table has none (2.5 rules).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from cashflow.config import load_settings
from cashflow.db.models.ai import LlmUsage
from cashflow.db.models.mail import EmailMessage
from cashflow.db.models.search import Dispute
from cashflow.disputes.triage import dispute_id_for
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.credit_notes import credit_note_workflow_id
from cashflow.workflows.disputes import dispute_workflow_id
from cashflow.workflows.mail import email_workflow_id


class CostError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class CostLine:
    at: str
    step: str
    model: str
    prompt: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal
    mode: str
    status: str
    workflow: str  # email | dispute | saga


@dataclass(frozen=True, slots=True)
class CostReport:
    email_id: uuid.UUID
    dispute_ref: str | None
    lines: list[CostLine]

    @property
    def total(self) -> Decimal:
        return sum((line.cost_usd for line in self.lines), Decimal(0))


async def _email(
    s: AsyncSession, email_id: uuid.UUID | None, dispute_ref: str | None
) -> EmailMessage:
    if dispute_ref is not None:
        d = await s.scalar(select(Dispute).where(Dispute.ref == dispute_ref.strip().upper()))
        if d is None:
            raise CostError(f"no dispute {dispute_ref!r} in this tenant")
        if d.source_email_id is None:
            raise CostError(f"{d.ref} did not come from an email (a past dispute): no model calls")
        email_id = d.source_email_id
    if email_id is not None:
        email = await s.get(EmailMessage, email_id)
        if email is None:
            raise CostError(f"no email {email_id} in this tenant")
        return email
    newest = await s.scalar(select(EmailMessage).order_by(EmailMessage.received_at.desc()).limit(1))
    if newest is None:
        raise CostError("this tenant has no stored email yet")
    return newest


async def cost_report(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    *,
    email_id: uuid.UUID | None = None,
    dispute_ref: str | None = None,
) -> CostReport:
    t = str(tenant_id)
    async with tenant_transaction(sessions, tenant_id) as s:
        email = await _email(s, email_id, dispute_ref)
        d = str(dispute_id_for(t, str(email.id)))
        workflows = {
            email_workflow_id(t, str(email.connection_id), email.provider_message_id): "email",
            dispute_workflow_id(t, d): "dispute",
            credit_note_workflow_id(t, d): "saga",
        }
        ref = await s.scalar(select(Dispute.ref).where(Dispute.id == uuid.UUID(d)))
        rows = (
            await s.scalars(
                select(LlmUsage)
                .where(LlmUsage.workflow_id.in_(sorted(workflows)))
                .order_by(LlmUsage.created_at, LlmUsage.id)
            )
        ).all()
    lines = [
        CostLine(
            at=r.created_at.strftime("%H:%M:%S"),
            step=r.task.value,
            model=r.model or "-",
            prompt=f"{r.prompt_name}@v{r.prompt_version}",
            input_tokens=r.input_tokens,
            output_tokens=r.output_tokens,
            cached_tokens=r.cached_tokens,
            cache_write_tokens=r.cache_write_tokens,
            cost_usd=r.cost_usd,
            mode=r.mode.value,
            status=r.status.value,
            workflow=workflows[r.workflow_id or ""],
        )
        for r in rows
    ]
    return CostReport(email.id, ref, lines)


def render(report: CostReport) -> str:
    head = f"email {report.email_id}" + (
        f" -> dispute {report.dispute_ref}" if report.dispute_ref else " (no dispute)"
    )
    out = [
        head,
        f"{'time':8}  {'from':7}  {'step':8}  {'model':18}  {'prompt':28}  {'in':>7}  {'out':>6}"
        f"  {'cache rd':>8}  {'cache wr':>8}  {'cost_usd':>10}  {'mode':6}  status",
    ]
    for x in report.lines:
        out.append(
            f"{x.at:8}  {x.workflow:7}  {x.step:8}  {x.model[:18]:18}  {x.prompt[:28]:28}"
            f"  {x.input_tokens:>7}  {x.output_tokens:>6}  {x.cached_tokens:>8}"
            f"  {x.cache_write_tokens:>8}  {x.cost_usd:>10.6f}  {x.mode:6}  {x.status}"
        )
    live = sum(1 for x in report.lines if x.mode == "live")
    out.append(
        f"total: {len(report.lines)} call(s), {live} live, cost USD {report.total:.6f}"
        if report.lines
        else "total: no model calls recorded for this email"
    )
    return "\n".join(out)


async def main_async(slug: str, email_id: str | None, dispute: str | None) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        tenant = next((t for t in await list_active_tenants(sessions) if t.slug == slug), None)
        if tenant is None:
            print(f"no active tenant {slug!r}")
            return 2
        try:
            wanted = uuid.UUID(email_id) if email_id else None
        except ValueError:
            print(f"EMAIL_ID is not a uuid: {email_id!r}")
            return 2
        try:
            report = await cost_report(
                sessions, tenant.tenant_id, email_id=wanted, dispute_ref=dispute or None
            )
        except CostError as exc:
            print(exc)
            return 2
        print(render(report))
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Model-call cost of one email or dispute")
    parser.add_argument("--tenant", default="rimalcrest")
    who = parser.add_mutually_exclusive_group()
    who.add_argument("--email-id", default=None)
    who.add_argument("--dispute", default=None, help="e.g. D-2026-0001")
    args = parser.parse_args()
    return asyncio.run(main_async(args.tenant, args.email_id, args.dispute))


if __name__ == "__main__":
    sys.exit(main())
