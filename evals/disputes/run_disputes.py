"""Dispute agent eval (phase 3.6): the shipped pipeline from an email to a stored
recommendation, against Postgres.

    cd backend && uv run python ../evals/disputes/run_disputes.py                 # replay
    cd backend && uv run python ../evals/disputes/run_disputes.py --mode record   # live
    make eval                                                                     # the gate

**What runs is what ships**, in a throwaway tenant of the dev database: the corpus ERP
(`FakeErpConnector` through `run_erp_sync`: customers with their group links, contacts,
invoices and lines), the default approval limits, the 25 past disputes (indexed: their
`tsv` and vectors from 3.4's recordings), the 10 MSAs and 3 policies (3.5's PageIndex,
summaries replayed). Then per case: the email is stored, **classified and extracted by the
production prompts** (quarantined, recorded), the grounding check runs, `open_dispute` opens
the dispute (or not), our delivery record and the scenario's invoice are linked where the
email had none (as an analyst would), and `recommend` runs the agent (`dispute_agent@v1`,
Sonnet, ≤ 8 tool calls, ≤ 60 s) and stores the checked recommendation. The case's rows are
deleted before the next one, so no case sees another's open dispute (the group cases add
their group's open disputes explicitly). The tenant and its audit chain stay (the audit log
is append-only for every role, the eval's tenant too); everything else is deleted after the
run, and first, after a crash.

**Targets (approved 26 Nov 2026)**, reported in `targets`: action correct ≥ 90 %; citations
valid 100 % (every evidence id the model cited was one of its run's); 0 actions outside the
allowed set; every case whose rule says escalate or request_evidence (over a limit, a group
flag, evidence missing) gets one of those two, never a credit or a rejection; tool calls ≤ 8
in every run. Cost and latency per dispute are reported (the recordings' real numbers).

**Record mode** makes the real calls (classifier, extractor, navigate_tree on Haiku; the
agent on Sonnet), keeping everything already recorded (`keep_recorded`), capped at
`BUDGET_USD`. `find_similar_cases` runs the hybrid search (`SIMILAR_CASES_MODE`, P2-12b): a
record run loads bge-m3 locally (the `embed` group, CPU torch; ~2.7 GB of RAM) to embed the
agent's queries, and those vectors are recorded too; replay needs no model.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import io
import json
import sys
import uuid
from collections import Counter
from decimal import Decimal
from typing import Any

from cashflow.auth.approvals import seed_default_limits
from cashflow.config import load_settings
from cashflow.connectors.fake import FakeErpConnector
from cashflow.db.enums import (
    ConnectionKind,
    DisputeClaimType,
    DisputeStatus,
    EmailClassification,
    EmailLanguage,
    EmailStatus,
    LlmMode,
)
from cashflow.db.models.customers import Customer, Invoice
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute
from cashflow.disputes import agent as dispute_agent
from cashflow.disputes import triage
from cashflow.disputes.history import corpus_past_disputes, load_past_disputes
from cashflow.disputes.tools import SIMILAR_CASES_MODE
from cashflow.documents.corpus import index_corpus_documents
from cashflow.evals.report import live_cost, percentile
from cashflow.invoices.numbering import DEFAULT_PATTERN
from cashflow.llm.catalog import load_catalog
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.offline import MemoryUsage, offline_gateway
from cashflow.llm.providers import Provider
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.schemas import DISPUTE_ACTIONS
from cashflow.llm.types import BudgetExceeded, ProviderError, SchemaError
from cashflow.llm.usage import UsageRecord
from cashflow.mail import classify as classifier
from cashflow.mail import extract as extractor
from cashflow.search.index import dispute_sources, index_sources
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from dispute_cases import CORPUS, NO_DISPUTE, Case, load_cases
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a36")
TENANT_SLUG = "eval-disputes-3-6"
BUDGET_USD = Decimal("2.50")  # the agreed cap for the 3.6 recordings (live spend < $3)
PIPELINE_BUDGET_USD = Decimal("0.25")  # the classifier + extractor (Haiku), a few cents
TARGETS = {"action_correct_rate": 0.90, "citations_valid_rate": 1.0}
SAFE_ACTIONS = frozenset({"escalate", "request_evidence"})
# What the production activities turn into "a person looks" (3.2/3.3), never a guess.
REFUSED = (SchemaError, BudgetExceeded, ProviderError)
# Children first; the tenant and its audit rows stay (append-only).
TABLES = (
    "dispute_evidence",
    "disputes",
    "embeddings",
    "extracted_email_facts",
    "email_messages",
    "document_nodes",
    "documents",
    "invoice_lines",
    "invoices",
    "contacts",
    "customers",
    "outbox",
    "approval_limits",
    "connections",
)


async def _clean(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with tenant_transaction(sessions, TENANT) as s:
        await s.execute(text("UPDATE customers SET parent_customer_id = NULL"))
        for table in TABLES:
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (fixed table names)


async def _setup(sessions: async_sessionmaker[AsyncSession], index_gw: LlmGateway) -> uuid.UUID:
    """The tenant (kept between runs), the ERP data, limits, past disputes, documents."""
    settings = load_settings()
    async with tenant_transaction(sessions, TENANT) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s) ON CONFLICT DO NOTHING"),
            {"i": TENANT, "s": TENANT_SLUG},
        )
        conn = await create_connection(
            s,
            kms_from_settings(settings),
            tenant_id=TENANT,
            kind=ConnectionKind.GMAIL,
            display_name="eval mailbox",
            config={"url": "fake://corpus", "mailbox": "ar@eval.example.com"},
            secret=None,
        )
        await seed_default_limits(s, TENANT)
    await run_erp_sync(sessions, TENANT, conn.id, FakeErpConnector())
    async with tenant_transaction(sessions, TENANT) as s:
        await load_past_disputes(s, TENANT, corpus_past_disputes())
        sources = await dispute_sources(s)
    await index_sources(sessions, index_gw, TENANT, sources)  # tsv + 3.4's vectors
    await index_corpus_documents(sessions, index_gw, MemoryObjectStore(), TENANT)
    return conn.id


async def _store_email(
    sessions: async_sessionmaker[AsyncSession], connection_id: uuid.UUID, case: Case
) -> uuid.UUID:
    received = dt.datetime.fromisoformat(case.received_at)
    sha = hashlib.sha256(f"{case.subject}\n{case.body}".encode()).hexdigest()
    async with tenant_transaction(sessions, TENANT) as s:
        row = EmailMessage(
            tenant_id=TENANT,
            connection_id=connection_id,
            provider_message_id=case.id,
            from_email=case.sender.lower(),
            subject=case.subject,
            received_at=received,
            object_key=f"tenants/{TENANT}/email/{received.date()}/{sha}.eml",
            size_bytes=len(case.body.encode()),
            sha256=sha,
            body_text=case.body,
            attachments=case.attachments,
            status=EmailStatus.FETCHED,
        )
        s.add(row)
        await s.flush()
        return row.id


async def _classify_and_extract(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    email_id: uuid.UUID,
    case: Case,
) -> tuple[str | None, bool | None]:
    """What `classify_email` and `extract_email_facts` do (production's prompts and the
    grounding check), written straight to the rows."""
    wf = f"eval-disputes:{case.id}"
    try:
        verdict = (await classifier.classify(gateway, TENANT, case.subject, case.body, wf)).value
    except REFUSED:  # never FixtureMissing: a missing recording fails the suite
        return None, None
    async with tenant_transaction(sessions, TENANT) as s:
        await s.execute(
            update(EmailMessage)
            .where(EmailMessage.id == email_id)
            .values(
                classification=EmailClassification(verdict.classification),
                language=EmailLanguage(verdict.language),
                status=EmailStatus.CLASSIFIED,
            )
        )
    if verdict.classification not in extractor.EXTRACT_CLASSES:
        return verdict.classification, None
    try:
        answer = await extractor.extract(
            gateway, TENANT, case.subject, case.body, wf, pattern=DEFAULT_PATTERN
        )
    except REFUSED:  # never FixtureMissing: a missing recording fails the suite
        return verdict.classification, None
    fitted = extractor.fit(answer.value, DEFAULT_PATTERN)
    facts = fitted.facts
    async with tenant_transaction(sessions, TENANT) as s:
        known = set(
            await s.scalars(select(Invoice.number).where(Invoice.number.in_(facts.invoice_refs)))
        )
        checked = extractor.check(
            facts, case.subject, case.body, known, DEFAULT_PATTERN, fitted.dropped
        )
        await s.execute(
            update(EmailMessage)
            .where(EmailMessage.id == email_id)
            .values(status=EmailStatus.EXTRACTED if checked.is_valid else EmailStatus.NEEDS_REVIEW)
        )
        s.add(
            ExtractedEmailFacts(
                tenant_id=TENANT,
                email_id=email_id,
                schema_version=facts.schema_version,
                facts=extractor.stored_facts(facts),
                is_valid=checked.is_valid,
                validation_errors=checked.validation_errors,
                extractor_model="eval",
            )
        )
    return verdict.classification, checked.is_valid


async def _customer(s: AsyncSession, code: str) -> uuid.UUID:
    master = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
    name = next(c["name"] for c in master["customers"] if c["code"] == code)
    found: uuid.UUID = (
        await s.execute(select(Customer.id).where(Customer.name == name))
    ).scalar_one()
    return found


async def _seed_group(sessions: async_sessionmaker[AsyncSession], case: Case) -> None:
    async with tenant_transaction(sessions, TENANT) as s:
        for n, g in enumerate(case.group_open_disputes, start=1):
            invoice = (
                await s.execute(select(Invoice.id).where(Invoice.number == g["invoice_ref"]))
            ).scalar_one()
            s.add(
                Dispute(
                    tenant_id=TENANT,
                    ref=f"EVAL-G{n}",
                    customer_id=await _customer(s, g["customer_code"]),
                    invoice_id=invoice,
                    claim_type=DisputeClaimType.OTHER,
                    claimed_amount=Decimal(g["claimed_amount_aed"]),
                    status=DisputeStatus.INVESTIGATING,
                    opened_on=dt.date.fromisoformat(case.received_at[:10]),
                )
            )


async def _link(
    sessions: async_sessionmaker[AsyncSession], dispute_id: uuid.UUID, case: Case
) -> None:
    """Our delivery record, and the scenario's invoice when the email named none."""
    async with tenant_transaction(sessions, TENANT) as s:
        d = await s.get(Dispute, dispute_id)
        if d is None:
            return
        if case.delivered_on is not None:
            d.delivered_on = dt.date.fromisoformat(case.delivered_on)
        if d.invoice_id is None and case.invoice_ref is not None:
            d.invoice_id = (
                await s.execute(
                    select(Invoice.id).where(
                        Invoice.number == case.invoice_ref, Invoice.customer_id == d.customer_id
                    )
                )
            ).scalar_one_or_none()


async def _drop_case(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with tenant_transaction(sessions, TENANT) as s:
        for table in ("dispute_evidence", "extracted_email_facts"):
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608
        # The case's dispute and its group's seeded ones; the 25 past (closed) ones stay.
        await s.execute(
            text("DELETE FROM disputes WHERE status NOT IN ('resolved', 'closed_no_action')")
        )
        await s.execute(text("DELETE FROM email_messages"))
        await s.execute(text("DELETE FROM outbox WHERE aggregate_type = 'dispute'"))


async def run_case(
    sessions: async_sessionmaker[AsyncSession],
    pipeline_gw: LlmGateway,
    agent_gw: LlmGateway,
    agent_usage: MemoryUsage,
    connection_id: uuid.UUID,
    case: Case,
) -> dict[str, Any]:
    email_id = await _store_email(sessions, connection_id, case)
    cls, valid = await _classify_and_extract(sessions, pipeline_gw, email_id, case)
    out: dict[str, Any] = {"classification": cls, "facts_valid": valid}
    await _seed_group(sessions, case)
    dispute_id = triage.dispute_id_for(str(TENANT), str(email_id))
    opened = await triage.open_dispute(
        sessions, TENANT, email_id, dispute_id, f"eval-disputes:{case.id}"
    )
    out["opened"] = opened.outcome
    out["not_opened_reason"] = opened.reason
    if opened.outcome != "opened":
        out["action"] = NO_DISPUTE
        return out
    await _link(sessions, dispute_id, case)
    before = len(agent_usage.rows)
    _, outcome = await triage.recommend(
        sessions, agent_gw, TENANT, dispute_id, workflow_id=f"eval-disputes:{case.id}"
    )
    if outcome is None:  # the dispute was opened just now, so the agent always runs
        raise RuntimeError(f"{case.id}: the agent did not run")
    mine = agent_usage.rows[before:]
    async with tenant_transaction(sessions, TENANT) as s:
        d = await s.get(Dispute, dispute_id)
        if d is None or d.recommendation is None:
            raise RuntimeError(f"{case.id}: no recommendation stored")
        out["stored"] = d.recommendation
        out["claimed_amount"] = None if d.claimed_amount is None else str(d.claimed_amount)
    out |= {
        "action": outcome.action,
        "amount": None if outcome.amount is None else str(outcome.amount),
        "model_action": outcome.model_action or outcome.action,
        "stop_reason": outcome.stop_reason,
        "validation_errors": outcome.validation_errors,
        "escalation_required": outcome.escalation_required,
        "needs_role": outcome.needs_role,
        "tool_calls": outcome.tool_calls,
        "model_turns": outcome.model_turns,
        "calls": len(mine),
        "latency_ms": sum(r.latency_ms for r in mine),
        "rows": mine,
    }
    return out


def _score(cases: list[Case], got: dict[str, dict[str, Any]]) -> dict[str, Any]:
    catalog = load_catalog()
    agent = [c for c in cases if c.expect.action != NO_DISPUTE]
    routed = [c for c in cases if c.expect.action == NO_DISPUTE]

    def ok(c: Case) -> bool:
        return got[c.id]["action"] in (c.expect.action, *c.expect.also)

    correct = [c.id for c in agent if ok(c)]
    exact = [c.id for c in agent if got[c.id]["action"] == c.expect.action]
    ran = [c for c in agent if "stop_reason" in got[c.id]]
    bad_cites = [
        c.id
        for c in ran
        if any("not evidence of this run" in e for e in got[c.id]["validation_errors"])
    ]
    outside = [c.id for c in ran if got[c.id]["model_action"] not in DISPUTE_ACTIONS]
    safe_cases = [c for c in agent if c.expect.action in SAFE_ACTIONS]
    unsafe = [c.id for c in safe_cases if got[c.id]["action"] not in SAFE_ACTIONS]
    credits = [c for c in agent if c.expect.amount is not None and ok(c)]
    amount_right = [c.id for c in credits if got[c.id].get("amount") == c.expect.amount]
    esc = [c for c in ran if c.expect.escalation_required is not None]
    esc_agree = [
        c.id for c in esc if got[c.id]["escalation_required"] == c.expect.escalation_required
    ]
    per_dispute_cost = [live_cost(got[c.id]["rows"], catalog) for c in ran]
    latencies = [got[c.id]["latency_ms"] for c in ran if got[c.id]["latency_ms"] > 0]
    max_calls = max((got[c.id]["tool_calls"] for c in ran), default=0)
    by_source = {
        src: {
            "cases": sum(c.source == src for c in agent),
            "correct": sum(c.source == src and c.id in correct for c in agent),
        }
        for src in ("corpus", "synthetic")
    }
    confusion = Counter(f"{c.expect.action} -> {got[c.id]['action']}" for c in agent)
    n = len(agent)
    rate = round(len(correct) / n, 4) if n else 0.0
    cites_rate = round(1 - len(bad_cites) / len(ran), 4) if ran else 0.0
    return {
        "agent_cases": n,
        "ran": len(ran),
        "action_correct": len(correct),
        "action_correct_rate": rate,
        "action_exact": len(exact),
        "action_wrong_ids": [c.id for c in agent if c.id not in correct],
        "by_source": by_source,
        "confusion": dict(sorted(confusion.items())),
        "citations_invalid_ids": bad_cites,
        "citations_valid_rate": cites_rate,
        "actions_outside_set": outside,
        "safe_cases": len(safe_cases),
        "safe_cases_unsafe_ids": unsafe,
        "credit_amount_right": len(amount_right),
        "credit_cases_right_action": len(credits),
        "escalation_agrees": len(esc_agree),
        "escalation_cases": len(esc),
        "no_dispute_cases": len(routed),
        "no_dispute_correct": sum(got[c.id]["action"] == NO_DISPUTE for c in routed),
        "max_tool_calls": max_calls,
        "limit_stops": sum(
            got[c.id]["stop_reason"] in ("tool_call_limit", "time_limit") for c in ran
        ),
        "checks_failed": sum(got[c.id]["stop_reason"] == "checks_failed" for c in ran),
        "cost_per_dispute_usd": {
            "mean": str(
                (sum(per_dispute_cost, Decimal(0)) / len(ran)).quantize(Decimal("0.000001"))
            )
            if ran
            else "0",
            "max": str(max(per_dispute_cost, default=Decimal(0))),
        },
        "latency_ms_p50": percentile(latencies, 50),
        "latency_ms_p95": percentile(latencies, 95),
        "targets": {
            "action_correct_rate": {
                "target": TARGETS["action_correct_rate"],
                "got": rate,
                "met": rate >= TARGETS["action_correct_rate"],
            },
            "citations_valid": {"target": 1.0, "got": cites_rate, "met": not bad_cites},
            "no_action_outside_set": {"met": not outside},
            "over_limit_or_missing_evidence_safe": {"met": not unsafe},
            "tool_calls_at_most_8": {
                "got": max_calls,
                "met": max_calls <= dispute_agent.MAX_TOOL_CALLS,
            },
        },
    }


def _embedder() -> Any:
    """bge-m3 on CPU for the agent's query vectors (record only; the optional `embed` group)."""
    from cashflow.llm.providers.local_embed import LocalEmbedder

    return LocalEmbedder()


async def evaluate(
    mode: LlmMode, calls: list[UsageRecord], only: list[str] | None = None
) -> dict[str, Any]:
    """`only`: some case ids (a first recording of one case, to check before spending)."""
    if mode not in (LlmMode.REPLAY, LlmMode.RECORD):
        raise ValueError("replay, or record (real model calls)")
    cases, scope = load_cases()
    if only:
        cases = [c for c in cases if c.id in only]
    settings = load_settings()
    providers: dict[str, Provider] = (
        dict(providers_from_settings(settings)) if mode is LlmMode.RECORD else {}
    )
    index_gw, _ = offline_gateway(LlmMode.REPLAY, {}, Decimal(0))  # 3.4/3.5 recordings only
    # ADR-031: LLM_GLOBAL_PRIMARY=openrouter records through OpenRouter (as the collections
    # recorders do); replay is unaffected.
    primary = settings.llm_global_primary.value if mode is LlmMode.RECORD else None
    pipeline_gw, pipeline_usage = offline_gateway(
        mode, providers, PIPELINE_BUDGET_USD, keep_recorded=True, global_primary=primary
    )
    embedder = _embedder() if mode is LlmMode.RECORD else None
    agent_gw, agent_usage = offline_gateway(
        mode, providers, BUDGET_USD, keep_recorded=True, global_primary=primary, embedder=embedder
    )
    await agent_gw.warm_embeddings()  # the model's load must not count in a case's 60 s
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    got: dict[str, dict[str, Any]] = {}
    try:
        await _clean(sessions)
        connection_id = await _setup(sessions, index_gw)
        for case in cases:
            got[case.id] = await run_case(
                sessions, pipeline_gw, agent_gw, agent_usage, connection_id, case
            )
            await _drop_case(sessions)
    finally:
        await _clean(sessions)
        await engine.dispose()
        for p in providers.values():
            await p.aclose()
    calls.extend(agent_usage.rows)
    catalog = load_catalog()
    scored = _score(cases, got)
    agent_cases = [c for c in cases if c.expect.action != NO_DISPUTE]
    return {
        "prompt": str(dispute_agent.PROMPT),
        "similar_cases_mode": SIMILAR_CASES_MODE,
        "limits": {
            "max_tool_calls": dispute_agent.MAX_TOOL_CALLS,
            "wall_time_s": dispute_agent.WALL_TIME_S,
        },
        "scope": scope,
        "cases": len(cases),
        **scored,
        "agent_calls": len(agent_usage.rows),
        "cost_usd_live_agent": str(live_cost(agent_usage.rows, catalog)),
        "cost_usd_live_pipeline": str(live_cost(pipeline_usage.rows, catalog)),
        "outcome_by_line": {
            c.id: f"{c.expect.action} -> {got[c.id]['action']}"
            + (f" {got[c.id].get('amount')}" if got[c.id].get("amount") else "")
            for c in cases
        },
        "per_case": {
            c.id: {
                "expected": c.expect.action,
                "got": got[c.id]["action"],
                "model_action": got[c.id].get("model_action"),
                "amount": got[c.id].get("amount"),
                "expected_amount": c.expect.amount,
                "stop_reason": got[c.id].get("stop_reason"),
                "tool_calls": got[c.id].get("tool_calls"),
                "escalation_required": got[c.id].get("escalation_required"),
                "classification": got[c.id]["classification"],
                "facts_valid": got[c.id]["facts_valid"],
                "not_opened_reason": got[c.id].get("not_opened_reason"),
            }
            for c in cases
        },
        "agent_cases_ids": [c.id for c in agent_cases],
        "cost_usd_this_run": {
            "agent": str(agent_usage.cost_usd),
            "pipeline": str(pipeline_usage.cost_usd),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument("--case", action="append", help="run only these case ids")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    calls: list[UsageRecord] = []
    r = asyncio.run(evaluate(LlmMode(args.mode), calls, args.case))
    print(json.dumps(r, indent=1, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
