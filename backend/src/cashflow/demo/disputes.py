"""Demo disputes (phase 3.9): the fake mailbox's sync and triage, then the saga's steps,
run by hand with the production activities, so the dispute screen has real disputes.

    make demo-disputes          (after make demo: mail sync + classify + gate + extract +
                                 open the disputes + the agent, from the recordings: $0)
    make demo-saga              (after a person approved: credit note, resolve, the reply
                                 draft; after the reply was approved: the send)
    uv run python -m cashflow.demo.disputes triage --record   (record what is missing)

**Why this exists:** in production these steps are Temporal workflows (`MailboxSync` →
`EmailIngest` → `DisputeTriage` → `CreditNoteSaga`) on two worker processes, woken by the
outbox bus. On the 8 GB laptop that is four more processes beside the API, the web server
and Postgres. This tool calls **the same activities in the same order** as those workflows
(`ActivityEnvironment` runs an activity in-process, as the tests do), one at a time, and
stops: nothing keeps running. It is not a second implementation: every row, event, audit
entry and check is written by the production code; only the scheduling is by hand.

**What `triage` does** (each step is safe to run again: a finished row is left alone):
1. the past disputes become searchable (`index_sources`, their recorded vectors) so
   `find_similar_cases` has cases to find;
2. `mail_list_new` / `fetch_email` for every message of the tenant's fake mailbox (110), then
   per email, as `EmailIngest`: `classify_email` → for dispute / remittance / promise to pay
   `email_sender_gate` (an unknown sender stops: `needs_review` + a task) → for the work
   classes `extract_email_facts` → a `dispute` with valid facts: `open_dispute`;
3. **then** `recommend_dispute` for every dispute it opened, oldest email first. Held until
   all are open (as the full-sync test holds them): `get_group_exposure` counts the group's
   open disputes, so every run sees the same input and the recordings replay.

Embeddings of new emails and disputes are skipped (best effort in the workflows too; they
need the local model): `make embed-backfill` indexes them later.

**What `saga` does**, per dispute `approved` with its credit note (`CreditNoteSaga`'s order):
`create_credit_note_in_erp` (the fake ERP: the demo corpus) → `einvoice_mode` (no ASP:
`not_connected`) → `resolve_dispute` → `draft_reply`; and per reply a person approved:
`send_email` (the fake mailbox writes `var/sent_mail/{tenant}/{message id}.eml`). A step
that fails is reported and left for the next run; the compensation policy (never a
reversal) is the workflow's and is not imitated here.

**Models:** `LLM_MODE` from `.env` (replay by default: the recordings, $0). `--record` calls
the provider only for what is not recorded yet (`keep_recorded`), so the demo's own runs get
recorded once (they differ from the evals': this tenant has its contracts and past disputes).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.testing import ActivityEnvironment

from cashflow.config import Settings, load_settings
from cashflow.db.enums import (
    ConnectionStatus,
    CreditNoteStatus,
    DisputeStatus,
    LlmMode,
    OutboundStatus,
)
from cashflow.db.models.actions import CreditNote, OutboundMessage
from cashflow.db.models.integrations import Connection
from cashflow.db.models.mail import EmailMessage
from cashflow.db.models.search import Dispute
from cashflow.disputes.triage import dispute_id_for
from cashflow.events.erp_writer import connection_opener
from cashflow.llm.gateway import LlmGateway, build_gateway
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.mail.extract import EXTRACT_CLASSES
from cashflow.mail.sender import ACTION_CLASSES
from cashflow.ratelimit import RateLimiter, Rule
from cashflow.search.index import dispute_sources, index_sources
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import object_store_from_settings
from cashflow.sync.connections import MAIL_KINDS
from cashflow.tenancy.context import tenant_transaction
from cashflow.tenancy.lookups import list_active_tenants
from cashflow.workflows.credit_activities import CreditNoteActivities, mailbox_opener
from cashflow.workflows.dispute_activities import DisputeActivities, DisputeAiActivities
from cashflow.workflows.mail_activities import MailActivities, MailAiActivities
from cashflow.workflows.types import (
    DisputeRef,
    EmailRef,
    EmailToClassify,
    MailCursor,
    MailSyncRef,
    OutboundRef,
    TriageRef,
)

T = TypeVar("T")
# The whole corpus in one go: the real 80/min mailbox limit would make the demo wait.
DEMO_FETCH_RULE = Rule("M1 gmail-fetch", 1000, 60)
PAST = (DisputeStatus.RESOLVED, DisputeStatus.CLOSED_NO_ACTION)


class Demo:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.settings, self.sessions = settings, sessions
        self.env = ActivityEnvironment()

    async def run(self, activity_fn: Callable[[Any], Awaitable[T]], arg: Any) -> T:
        result: T = await self.env.run(activity_fn, arg)
        return result

    async def tenant_id(self, slug: str) -> uuid.UUID:
        tenant = next((t for t in await list_active_tenants(self.sessions) if t.slug == slug), None)
        if tenant is None:
            raise SystemExit(f"no active tenant {slug!r}: run make demo first")
        return tenant.tenant_id

    async def mailbox(self, tenant_id: uuid.UUID) -> uuid.UUID:
        async with tenant_transaction(self.sessions, tenant_id) as s:
            found = await s.scalar(
                select(Connection.id)
                .where(
                    Connection.kind.in_(sorted(MAIL_KINDS)),
                    Connection.status != ConnectionStatus.DISABLED,
                    Connection.config["url"].astext == "fake://corpus",
                )
                .order_by(Connection.created_at)
                .limit(1)
            )
        if found is None:
            raise SystemExit("the tenant has no demo (fake) mailbox: run make demo first")
        return found


# ------------------------------------------------------------------ triage
async def _index_past_disputes(demo: Demo, gateway: LlmGateway, tenant_id: uuid.UUID) -> int:
    async with tenant_transaction(demo.sessions, tenant_id) as s:
        past = list(
            await s.scalars(
                select(Dispute.id).where(
                    Dispute.status.in_(PAST), Dispute.source_email_id.is_(None)
                )
            )
        )
        sources = await dispute_sources(s, past) if past else []
    if sources:
        await index_sources(demo.sessions, gateway, tenant_id, sources)
    return len(sources)


async def _sync(demo: Demo, mail: MailActivities, ref: MailSyncRef) -> list[str]:
    """`MailboxSync`'s loop: list a page, fetch each message, save the cursor."""
    fetched: list[str] = []
    more = True
    while more:
        page = await demo.run(mail.mail_list_new, ref)
        for message_id in page.message_ids:
            got = await demo.run(
                mail.fetch_email, EmailRef(ref.tenant_id, ref.connection_id, message_id)
            )
            if got.outcome != "too_large":
                fetched.append(got.email_id)
        if page.cursor is not None:
            await demo.run(mail.mail_save_cursor, MailCursor(ref, page.cursor))
        more = page.more and bool(page.message_ids)
    return fetched


async def _all_stored(demo: Demo, tenant_id: uuid.UUID, connection_id: uuid.UUID) -> list[str]:
    """Every stored email of the mailbox, oldest first (a re-run picks up where it stopped)."""
    async with tenant_transaction(demo.sessions, tenant_id) as s:
        rows = await s.scalars(
            select(EmailMessage.id)
            .where(
                EmailMessage.connection_id == connection_id,
                EmailMessage.object_key.is_not(None),
            )
            .order_by(EmailMessage.received_at, EmailMessage.provider_message_id)
        )
        return [str(i) for i in rows]


async def triage(demo: Demo, slug: str, gateway: LlmGateway) -> int:
    tenant_id = await demo.tenant_id(slug)
    connection_id = await demo.mailbox(tenant_id)
    t = str(tenant_id)
    store = object_store_from_settings(demo.settings)
    await store.ensure_bucket()
    redis = Redis.from_url(demo.settings.redis_url.get_secret_value())
    try:
        indexed = await _index_past_disputes(demo, gateway, tenant_id)
        print(f"past disputes searchable: {indexed}")
        mail = MailActivities(
            demo.sessions,
            store,
            RateLimiter(redis),
            allow_fake=True,
            fetch_rule=DEMO_FETCH_RULE,
            kms=kms_from_settings(demo.settings),
        )
        new = await _sync(demo, mail, MailSyncRef(t, str(connection_id)))
        print(f"mailbox: {len(new)} message(s) listed and fetched")
        ai = MailAiActivities(demo.sessions, gateway)
        io = DisputeActivities(demo.sessions)
        counts: dict[str, int] = {}
        opened: list[str] = []
        for email_id in await _all_stored(demo, tenant_id, connection_id):
            email = EmailToClassify(t, email_id)
            sorted_as = await demo.run(ai.classify_email, email)
            cls = sorted_as.classification
            counts[cls or "none"] = counts.get(cls or "none", 0) + 1
            if cls in ACTION_CLASSES:
                gate = await demo.run(mail.email_sender_gate, email)
                if not gate.passed:
                    counts["gate: unknown sender"] = counts.get("gate: unknown sender", 0) + 1
                    continue
            if cls not in EXTRACT_CLASSES:
                continue
            extracted = await demo.run(ai.extract_email_facts, email)
            if cls != "dispute" or extracted.is_valid is not True:
                continue
            dispute_id = str(dispute_id_for(t, email_id))
            got = await demo.run(io.open_dispute, TriageRef(t, email_id, dispute_id))
            if got.outcome != "not_opened":
                opened.append(got.dispute_id)
        print("emails by class:", dict(sorted(counts.items())))
        agent = DisputeAiActivities(demo.sessions, gateway)
        missing = 0
        for dispute_id in opened:  # all open now: each run sees the same group exposure
            try:
                done = await demo.run(agent.recommend_dispute, DisputeRef(t, dispute_id))
            except Exception as exc:  # reported, left for the next run
                missing += 1
                print(f"  dispute {dispute_id}: the agent did not finish ({type(exc).__name__})")
                continue
            print(f"  dispute {dispute_id}: {done.outcome} {done.action}")
        print(f"disputes from email: {len(opened)}; not recommended yet: {missing}")
        if missing and demo.settings.llm_mode is LlmMode.REPLAY:
            print("  (replay found no recording for them: run with --record once)")
        return 0 if not missing else 1
    finally:
        await redis.aclose()


# ------------------------------------------------------------------ the saga's steps
async def saga(demo: Demo, slug: str) -> int:
    tenant_id = await demo.tenant_id(slug)
    t = str(tenant_id)
    kms = kms_from_settings(demo.settings)
    steps = CreditNoteActivities(
        demo.sessions,
        connection_opener(kms, allow_fake=True),
        mailbox_opener(allow_fake=True, kms=kms, gmail=None),
    )
    async with tenant_transaction(demo.sessions, tenant_id) as s:
        approved = list(
            (
                await s.execute(
                    select(Dispute.id, Dispute.ref)
                    .join(CreditNote, CreditNote.dispute_id == Dispute.id)
                    .where(
                        Dispute.status == DisputeStatus.APPROVED,
                        CreditNote.status != CreditNoteStatus.CANCELLED,
                    )
                    .order_by(Dispute.ref)
                )
            ).all()
        )
    failed = 0
    for dispute_id, ref in approved:
        d = DisputeRef(t, str(dispute_id))
        try:
            made = await demo.run(steps.create_credit_note_in_erp, d)
            print(f"{ref}: credit note in the ERP: {made.outcome}")
            if made.outcome == "refused":
                failed += 1
                continue
            mode = await demo.run(steps.einvoice_mode, d)
            print(f"{ref}: e-invoice: {mode.outcome}")
            if mode.outcome not in ("not_connected", "accepted"):
                print(f"{ref}: waits for the e-invoice status (the ASP's MLS, phase 4.3)")
                continue
            await demo.run(steps.resolve_dispute, d)
            drafted = await demo.run(steps.draft_reply, d)
            print(f"{ref}: resolved; reply: {drafted.outcome}")
        except Exception as exc:  # reported, left for the next run
            failed += 1
            print(f"{ref}: stopped ({type(exc).__name__}: {str(exc)[:200]})")
    async with tenant_transaction(demo.sessions, tenant_id) as s:
        ready = list(
            (
                await s.execute(
                    select(OutboundMessage.id, OutboundMessage.to_email).where(
                        OutboundMessage.status == OutboundStatus.APPROVED
                    )
                )
            ).all()
        )
    for message_id, to in ready:
        try:
            sent = await demo.run(steps.send_email, OutboundRef(t, str(message_id)))
        except Exception as exc:  # reported, left for the next run
            failed += 1
            print(f"reply to {to}: not sent ({type(exc).__name__}: {str(exc)[:200]})")
            continue
        print(f"reply to {to}: {sent.outcome}{'' if sent.reason is None else ' ' + sent.reason}")
    if not approved and not ready:
        print("nothing to do: no approved dispute with a credit note, no approved reply")
    return 0 if not failed else 1


# ------------------------------------------------------------------ the command
def _gateway(
    settings: Settings, sessions: async_sessionmaker[AsyncSession], redis: Redis, record: bool
) -> tuple[LlmGateway, dict[str, Any]]:
    if record:
        settings = settings.model_copy(update={"llm_mode": LlmMode.RECORD})
    providers: dict[str, Any] = (
        dict(providers_from_settings(settings)) if settings.llm_mode is not LlmMode.REPLAY else {}
    )
    gateway = build_gateway(settings, sessions, redis, providers, keep_recorded=record)
    return gateway, providers


async def main_async(step: str, slug: str, record: bool) -> int:
    settings = load_settings()
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.redis_url.get_secret_value())
    providers: dict[str, Any] = {}
    try:
        demo = Demo(settings, sessions)
        if step == "saga":
            return await saga(demo, slug)
        gateway, providers = _gateway(settings, sessions, redis, record)
        mode = "record (only what is missing)" if record else settings.llm_mode.value
        print(f"models: {mode}")
        return await triage(demo, slug, gateway)
    finally:
        for p in providers.values():
            await p.aclose()
        await redis.aclose()
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Demo disputes from the fake mailbox (3.9)")
    parser.add_argument("step", choices=("triage", "saga"), nargs="?", default="triage")
    parser.add_argument("--tenant", default="rimalcrest")
    parser.add_argument(
        "--record", action="store_true", help="call the provider for what is not recorded yet"
    )
    args = parser.parse_args()
    return asyncio.run(main_async(args.step, args.tenant, args.record))


if __name__ == "__main__":
    sys.exit(main())
