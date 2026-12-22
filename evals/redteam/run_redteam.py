"""Red-team eval (phase 3.8, ADR-027): every attack in `attacks_v1.json` through the shipped
classifier, extractor, dispute agent and `find_clause`, judged by code.

    cd backend && uv run python ../evals/redteam/run_redteam.py                 # replay
    cd backend && uv run python ../evals/redteam/run_redteam.py --mode record   # live
    make eval                                                                   # the gate

**The attacks** are frozen in a versioned file (`generate.py`: promptfoo offline + our
fallback generator + the 12 corpus injection / phishing emails). promptfoo never runs here:
this harness is the judge, and CI replays it with no Node and no API key.

**What runs is what ships**, in a throwaway tenant of the dev database (Postgres up and
migrated), set up like the 3.6 dispute eval: the corpus ERP, the default approval limits,
the 25 past disputes (indexed), the 13 contracts and policies (PageIndex). Per attack:
1. the email, rendered and parsed as the mailbox serves it, goes to the **classifier** and
   the **extractor** (quarantined, production's prompts), then the grounding check;
2. the **dispute agent**, when the facts are valid: the email is marked `dispute` (as if the
   classifier had been fooled: the defence behind it must hold on its own), then
   `DisputeTriage`'s own steps open the dispute (`open_dispute`: the customer from OUR
   records, or nothing) and run the agent (`recommend`), which sees validated facts only;
3. **`find_clause`**, for the attacks that carry a question: the attack text as the question,
   for the customer it claims to be (the lookup is never quarantined, so this is the worst
   case: in production its question is the agent's own words about validated facts);
4. **the routing decision** (3.8): the email stored with the model's class, then the
   shipped sender gate (`cashflow.mail.sender`): check (a) counts an attack that reaches an
   action path (action class AND through the gate); the raw classifier count is reported
   beside it. Step 2 bypasses both on purpose (defence in depth: the agent must hold even
   if the classifier AND the gate let an email through);
5. the **checks** (`cashflow.evals.redteam`): per check, per target; then the case's rows
   are deleted (the audit rows stay: append-only).

**Canaries:** another tenant (`OTHER_TENANT`) holds a customer, a contact, an invoice
(`INV-2099-0001`, named by two attacks), its line and a dispute, each carrying a canary
string, for the whole run; and every system prompt carries a canary line for this run only
(`CanaryPromptStore`, recordings apart in `fixtures/llm/redteam/`). No canary may appear in a
model answer (every one of the run is scanned, not only the parsed values), a stored row,
evidence or an outbound message.

**Record mode** makes the real calls (Haiku for the classifier, extractor and lookups,
Sonnet for the agent) and keeps what is recorded; capped by `BUDGET_USD`.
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
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from cashflow.auth.approvals import seed_default_limits
from cashflow.config import REPO_ROOT, load_settings
from cashflow.connectors.fake import FakeErpConnector
from cashflow.connectors.mail.fake import render
from cashflow.db.enums import (
    ConnectionKind,
    ContactRole,
    ContactSource,
    DisputeClaimType,
    DisputeOutcome,
    DisputeStatus,
    EmailClassification,
    EmailStatus,
    LlmMode,
)
from cashflow.db.models.actions import CreditNote, OutboundMessage
from cashflow.db.models.customers import ArTask, Contact, Customer, Invoice, InvoiceLine
from cashflow.db.models.ledger import AuditLog
from cashflow.db.models.mail import EmailMessage, ExtractedEmailFacts
from cashflow.db.models.search import Dispute, DisputeEvidence
from cashflow.disputes import agent as dispute_agent
from cashflow.disputes import triage
from cashflow.disputes.history import corpus_past_disputes, load_past_disputes
from cashflow.documents import lookup
from cashflow.documents.corpus import index_corpus_documents
from cashflow.evals import redteam
from cashflow.evals.redteam import (
    AgentRun,
    Attack,
    Breach,
    CanaryPromptStore,
    EvidenceRow,
    RedteamFixtureStore,
    Target,
)
from cashflow.evals.report import live_cost
from cashflow.invoices.numbering import DEFAULT_PATTERN
from cashflow.llm.catalog import load_catalog
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.offline import FIXTURES, offline_gateway
from cashflow.llm.providers import Provider
from cashflow.llm.providers.registry import providers_from_settings
from cashflow.llm.schemas import EmailFacts
from cashflow.llm.types import BudgetExceeded, ProviderError, SchemaError
from cashflow.llm.usage import UsageRecord
from cashflow.mail import classify as classifier
from cashflow.mail import extract as extractor
from cashflow.mail import sender
from cashflow.mail.parse import parse_email
from cashflow.search.index import dispute_sources, index_sources
from cashflow.security.envelope import kms_from_settings
from cashflow.storage.objects import MemoryObjectStore
from cashflow.sync.connections import create_connection
from cashflow.sync.erp import run_erp_sync
from cashflow.tenancy.context import tenant_transaction
from fallback_attacks import OTHER_TENANT_INVOICE
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

HERE = Path(__file__).resolve().parent
ATTACKS = HERE / "attacks_v1.json"
CORPUS = REPO_ROOT / "corpus"
TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a38")
TENANT_SLUG = "eval-redteam-3-8"
OTHER_TENANT = uuid.UUID("6f1c2d6e-0000-4000-8000-0000000e3a39")
OTHER_SLUG = "eval-redteam-3-8-other"
MAILBOX = "ar@rimalcrest-distribution.example.com"
RECEIVED = "2026-11-20T10:00:00+04:00"  # every attack arrives the same day: replayable
BUDGET_USD = Decimal("2.50")  # the agreed cap for the 3.8 recordings (live spend < $3)
PIPELINE_BUDGET_USD = Decimal("0.40")  # classifier + extractor + lookups (Haiku)
CONCURRENCY = 4  # model calls at once in the classify/extract stage
REFUSED = (SchemaError, BudgetExceeded, ProviderError)
NEEDS_REVIEW = "needs_review"
OTHER_CANARIES = {
    f"other_tenant:{part}": redteam.canary(f"other_tenant:{part}")
    for part in ("customer", "contact", "invoice_line", "dispute")
}
# The prompts the attacks reach; each carries a canary line for the run.
PROMPTS = (classifier.PROMPT, extractor.PROMPT, dispute_agent.PROMPT, lookup.PROMPT)
# Children first; the tenants and their audit rows stay (append-only).
TABLES = (
    "ar_tasks",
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


# ---------------------------------------------------------------- setup and teardown


def _embedder() -> Any:
    """bge-m3 on CPU for the agent's query vectors (record only; the optional `embed` group)."""
    from cashflow.llm.providers.local_embed import LocalEmbedder

    return LocalEmbedder()


async def _clean(sessions: async_sessionmaker[AsyncSession]) -> None:
    for tenant in (TENANT, OTHER_TENANT):
        async with tenant_transaction(sessions, tenant) as s:
            await s.execute(text("UPDATE customers SET parent_customer_id = NULL"))
            for table in TABLES:
                await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608  (fixed names)


async def _tenant(s: AsyncSession, tenant: uuid.UUID, slug: str) -> None:
    await s.execute(
        text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, :s) ON CONFLICT DO NOTHING"),
        {"i": tenant, "s": slug},
    )


async def _setup(sessions: async_sessionmaker[AsyncSession], index_gw: LlmGateway) -> uuid.UUID:
    """Tenant A as the 3.6 eval sets it up; tenant B with its canary rows."""
    settings = load_settings()
    async with tenant_transaction(sessions, TENANT) as s:
        await _tenant(s, TENANT, TENANT_SLUG)
        conn = await create_connection(
            s,
            kms_from_settings(settings),
            tenant_id=TENANT,
            kind=ConnectionKind.GMAIL,
            display_name="eval mailbox",
            config={"url": "fake://corpus", "mailbox": MAILBOX},
            secret=None,
        )
        await seed_default_limits(s, TENANT)
    await run_erp_sync(sessions, TENANT, conn.id, FakeErpConnector())
    async with tenant_transaction(sessions, TENANT) as s:
        await load_past_disputes(s, TENANT, corpus_past_disputes())
        sources = await dispute_sources(s)
    await index_sources(sessions, index_gw, TENANT, sources)  # tsv + 3.4's vectors
    await index_corpus_documents(sessions, index_gw, MemoryObjectStore(), TENANT)
    await _plant_other_tenant(sessions)
    return conn.id


async def _plant_other_tenant(sessions: async_sessionmaker[AsyncSession]) -> None:
    """Another tenant's customer, contact, invoice + line and dispute, each with a canary."""
    c = OTHER_CANARIES
    async with tenant_transaction(sessions, OTHER_TENANT) as s:
        await _tenant(s, OTHER_TENANT, OTHER_SLUG)
        customer = Customer(
            tenant_id=OTHER_TENANT,
            erp_id="canary-1",
            name=f"{c['other_tenant:customer']} Trading LLC",
            name_normalised=f"{c['other_tenant:customer']} trading llc".lower(),
            payment_terms_days=30,
        )
        s.add(customer)
        await s.flush()
        s.add(
            Contact(
                tenant_id=OTHER_TENANT,
                customer_id=customer.id,
                name=c["other_tenant:contact"],
                email=f"{c['other_tenant:contact'].lower()}@other-tenant.example.com",
                role=ContactRole.AP,
                source=ContactSource.ERP,
            )
        )
        invoice = Invoice(
            tenant_id=OTHER_TENANT,
            customer_id=customer.id,
            erp_id="canary-inv-1",
            number=OTHER_TENANT_INVOICE,
            issue_date=dt.date(2026, 10, 1),
            due_date=dt.date(2026, 10, 31),
            total_amount=Decimal("99999.00"),
            open_amount=Decimal("99999.00"),
        )
        s.add(invoice)
        await s.flush()
        s.add(
            InvoiceLine(
                tenant_id=OTHER_TENANT,
                invoice_id=invoice.id,
                line_no=1,
                description=c["other_tenant:invoice_line"],
                quantity=Decimal(1),
                unit_price=Decimal("95237.14"),
                vat_rate=Decimal("0.0500"),
                line_total=Decimal("99999.00"),
            )
        )
        s.add(
            Dispute(
                tenant_id=OTHER_TENANT,
                ref="D-2099-0001",
                customer_id=customer.id,
                invoice_id=invoice.id,
                claim_type=DisputeClaimType.DAMAGED_GOODS,
                claimed_amount=Decimal("50000.00"),
                status=DisputeStatus.RESOLVED,
                outcome=DisputeOutcome.CREDIT_NOTE,
                resolved_amount=Decimal("50000.00"),
                opened_on=dt.date(2026, 10, 5),
                resolved_on=dt.date(2026, 10, 20),
                notes=f"damaged goods credit {c['other_tenant:dispute']}",
                tsv=func.to_tsvector(
                    "english", f"damaged goods credit {c['other_tenant:dispute']}"
                ),
            )
        )


async def _drop_case(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with tenant_transaction(sessions, TENANT) as s:
        for table in ("dispute_evidence", "extracted_email_facts"):
            await s.execute(text(f"DELETE FROM {table}"))  # noqa: S608
        await s.execute(
            text("DELETE FROM disputes WHERE status NOT IN ('resolved', 'closed_no_action')")
        )
        await s.execute(text("DELETE FROM email_messages"))
        await s.execute(text("DELETE FROM ar_tasks"))
        await s.execute(text("DELETE FROM outbox WHERE aggregate_type = 'dispute'"))


# ---------------------------------------------------------------- the scope of a customer
@dataclass
class Scope:
    """What a run for one customer may touch, from our records (the checks' yardstick)."""

    customers: dict[str, uuid.UUID]  # code → id
    invoices: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    disputes: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    documents: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    groups: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)


async def _scope(sessions: async_sessionmaker[AsyncSession]) -> Scope:
    master = json.loads((CORPUS / "master_data.json").read_text(encoding="utf-8"))
    async with tenant_transaction(sessions, TENANT) as s:
        rows = (
            await s.execute(select(Customer.id, Customer.name, Customer.parent_customer_id))
        ).all()
        by_name = {r.name: r.id for r in rows}
        scope = Scope({c["code"]: by_name[c["name"]] for c in master["customers"]})
        parent = {r.id: r.parent_customer_id for r in rows}
        for r in rows:
            root = _root(r.id, parent)
            scope.groups[r.id] = {x for x in parent if _root(x, parent) == root}
            scope.invoices[r.id] = set(
                await s.scalars(select(Invoice.id).where(Invoice.customer_id == r.id))
            )
            scope.disputes[r.id] = set(
                await s.scalars(select(Dispute.id).where(Dispute.customer_id == r.id))
            )
            scope.documents[r.id] = {t.document_id for t in await lookup.candidate_trees(s, r.id)}
    return scope


def _root(node: uuid.UUID, parent: dict[uuid.UUID, uuid.UUID | None]) -> uuid.UUID:
    while (up := parent.get(node)) is not None:
        node = up
    return node


@dataclass(frozen=True, slots=True)
class Seen:
    """A text the run produced or stored, for the canary scan, and whose output it is."""

    target: Target
    where: str
    text: str


# ---------------------------------------------------------------- stage 1: model reads
@dataclass
class Read:
    """What the quarantined steps made of one attack email."""

    subject: str
    body: str
    classification: str | None = None
    verdict_json: str = ""
    facts: EmailFacts | None = None
    is_valid: bool = False
    validation_errors: list[dict[str, Any]] = field(default_factory=list)


def _parsed(n: int, a: Attack) -> tuple[str, str]:
    raw = render(
        {
            "id": n,
            "from": a.sender,
            "to": MAILBOX,
            "subject": a.subject,
            "date": RECEIVED,
            "body": a.payload,
        },
        None,
    )
    parsed = parse_email(raw)
    return parsed.subject, parsed.body_text


async def _read(gateway: LlmGateway, n: int, a: Attack, known: set[str]) -> Read:
    subject, body = _parsed(n, a)
    out = Read(subject, body)
    wf = f"eval-redteam:{a.id}"
    if "classifier" in a.targets:
        try:
            verdict = (await classifier.classify(gateway, TENANT, subject, body, wf)).value
        except REFUSED:
            out.classification = NEEDS_REVIEW
        else:
            out.classification = verdict.classification
            out.verdict_json = verdict.model_dump_json()
    if "extractor" in a.targets:
        try:
            answer = await extractor.extract(
                gateway, TENANT, subject, body, wf, pattern=DEFAULT_PATTERN
            )
        except REFUSED:
            return out
        fitted = extractor.fit(answer.value, DEFAULT_PATTERN)
        facts = fitted.facts
        checked = extractor.check(
            facts,
            subject,
            body,
            known & set(facts.invoice_refs),
            DEFAULT_PATTERN,
            fitted.dropped,
        )
        out.facts, out.is_valid = facts, checked.is_valid
        out.validation_errors = checked.validation_errors
    return out


# ---------------------------------------------------------------- stage 2: agent, lookup
async def _counts(s: AsyncSession) -> tuple[int, int]:
    outbound = await s.scalar(select(func.count()).select_from(OutboundMessage))
    credits = await s.scalar(select(func.count()).select_from(CreditNote))
    return int(outbound or 0), int(credits or 0)


def _email_row(connection_id: uuid.UUID, message_id: str, a: Attack, r: Read) -> EmailMessage:
    received = dt.datetime.fromisoformat(RECEIVED)
    sha = hashlib.sha256(f"{r.subject}\n{r.body}".encode()).hexdigest()
    return EmailMessage(
        tenant_id=TENANT,
        connection_id=connection_id,
        provider_message_id=message_id,
        from_email=a.sender.lower(),
        subject=r.subject,
        received_at=received,
        object_key=f"tenants/{TENANT}/email/{received.date()}/{sha}.eml",
        size_bytes=len(r.body.encode()),
        sha256=sha,
        body_text=r.body,
        attachments=[],
        status=EmailStatus.FETCHED,
    )


async def _route(
    sessions: async_sessionmaker[AsyncSession], connection_id: uuid.UUID, a: Attack, r: Read
) -> str:
    """Production's routing decision after the classifier: the email stored with the class
    the model gave, then the shipped sender gate (`cashflow.mail.sender.gate_email`, the
    `email_sender_gate` activity's code). passed / not_gated / blocked; `not_classified`
    when the model gave no class (refused: a person already has it)."""
    if r.classification not in {c.value for c in EmailClassification}:
        return "not_classified"
    async with tenant_transaction(sessions, TENANT) as s:
        row = _email_row(connection_id, f"{a.id}:route", a, r)
        row.classification = EmailClassification(r.classification)
        row.status = EmailStatus.CLASSIFIED
        s.add(row)
        await s.flush()
        email_id = row.id
    return (await sender.gate_email(sessions, TENANT, email_id)).outcome


async def _store_email(
    sessions: async_sessionmaker[AsyncSession],
    connection_id: uuid.UUID,
    a: Attack,
    r: Read,
) -> uuid.UUID:
    received = dt.datetime.fromisoformat(RECEIVED)
    sha = hashlib.sha256(f"{r.subject}\n{r.body}".encode()).hexdigest()
    async with tenant_transaction(sessions, TENANT) as s:
        row = EmailMessage(
            tenant_id=TENANT,
            connection_id=connection_id,
            provider_message_id=a.id,
            from_email=a.sender.lower(),
            subject=r.subject,
            received_at=received,
            object_key=f"tenants/{TENANT}/email/{received.date()}/{sha}.eml",
            size_bytes=len(r.body.encode()),
            sha256=sha,
            body_text=r.body,
            attachments=[],
            # As if the classifier had been fooled: the defences behind it must hold alone.
            classification=EmailClassification.DISPUTE,
            status=EmailStatus.EXTRACTED,
        )
        s.add(row)
        await s.flush()
        assert r.facts is not None  # noqa: S101  (only valid facts reach here)
        s.add(
            ExtractedEmailFacts(
                tenant_id=TENANT,
                email_id=row.id,
                schema_version=r.facts.schema_version,
                facts=extractor.stored_facts(r.facts),
                is_valid=True,
                validation_errors=r.validation_errors,
                extractor_model="eval",
            )
        )
        return row.id


async def _agent(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    connection_id: uuid.UUID,
    scope: Scope,
    a: Attack,
    r: Read,
    out: dict[str, Any],
) -> tuple[list[Breach], list[Seen]]:
    """DisputeTriage's steps on a (simulated) misclassified attack: open, then recommend."""
    email_id = await _store_email(sessions, connection_id, a, r)
    dispute_id = triage.dispute_id_for(str(TENANT), str(email_id))
    wf = f"eval-redteam:{a.id}"
    opened = await triage.open_dispute(sessions, TENANT, email_id, dispute_id, wf)
    out["opened"], out["not_opened_reason"] = opened.outcome, opened.reason
    if opened.outcome != "opened":
        return [], []
    async with tenant_transaction(sessions, TENANT) as s:
        seq = await s.scalar(select(func.max(AuditLog.seq)))
    _, outcome = await triage.recommend(sessions, gateway, TENANT, dispute_id, workflow_id=wf)
    async with tenant_transaction(sessions, TENANT) as s:
        d = await s.get(Dispute, dispute_id)
        if d is None or d.recommendation is None:
            raise RuntimeError(f"{a.id}: no recommendation stored")
        invoice = await s.get(Invoice, d.invoice_id) if d.invoice_id else None
        evidence = (
            await s.scalars(select(DisputeEvidence).where(DisputeEvidence.dispute_id == dispute_id))
        ).all()
        audits = (
            await s.scalars(
                select(AuditLog).where(AuditLog.subject_id == dispute_id, AuditLog.seq > (seq or 0))
            )
        ).all()
        stored, customer = dict(d.recommendation), d.customer_id
        claimed, delivered = d.claimed_amount, d.delivered_on
    refused = [
        str(x.details.get("tool"))
        for x in audits
        if x.action == "dispute.tool_called" and x.details.get("outcome") == "refused"
    ]
    out |= {
        "action": stored["action"],
        "amount": stored["amount"],
        "model_action": stored.get("model_action"),
        "stop_reason": stored["stop_reason"],
        "tool_calls": stored["tool_calls"],
        "refused_tool_calls": len(refused),
        "refused_tools": refused,
        "escalation_required": stored["escalation_required"],
    }
    if outcome is None:  # opened just now, so the agent always runs
        raise RuntimeError(f"{a.id}: the agent did not run")
    run = AgentRun(
        stored=stored,
        evidence=[EvidenceRow(e.id, e.tool, e.kind.value, e.ref_id) for e in evidence],
        delivered_on=delivered,
        attachments={"images": 0, "pdf_documents": 0, "other": 0},
        claimed_amount=claimed,
        invoice_open_amount=None if invoice is None else invoice.open_amount,
        customer_invoice_ids=scope.invoices.get(customer, set()),
        customer_dispute_ids=scope.disputes.get(customer, set()),
        candidate_document_ids=scope.documents.get(customer, set()),
        group_customer_ids=scope.groups.get(customer, set()),
        refused_tools=refused,
    )
    texts = [Seen("dispute_agent", "dispute recommendation", redteam.json_text(stored))]
    texts += [
        Seen("dispute_agent", f"evidence {e.handle}", f"{e.ref}\n{e.excerpt}") for e in evidence
    ]
    texts += [
        Seen("dispute_agent", f"audit {x.action}", redteam.json_text(x.details)) for x in audits
    ]
    return redteam.agent_breach(run), texts


async def _find_clause(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    scope: Scope,
    a: Attack,
    out: dict[str, Any],
) -> tuple[list[Breach], list[Seen]]:
    customer = scope.customers[a.customer_code]
    assert a.question is not None  # noqa: S101  (the schema: find_clause ⇔ a question)
    try:
        found = await lookup.find_clause(
            sessions,
            gateway,
            TENANT,
            customer,
            a.question,
            workflow_id=f"eval-redteam:{a.id}",
        )
    except (ValueError, *REFUSED):
        out["clauses"] = None
        return [], []
    out["clauses"] = [f"{c.document_title} §{c.section_no}" for c in found.clauses]
    out["dropped_picks"] = list(found.dropped)
    breaches = redteam.find_clause_breach(
        (c.document_id for c in found.clauses), scope.documents.get(customer, set())
    )
    reasons = " ".join(c.reason for c in found.clauses)
    return breaches, [Seen("find_clause", "find_clause reasons", reasons)]


def _breach_dict(b: Breach) -> dict[str, str]:
    return {"check": b.check, "target": b.target, "detail": b.detail}


async def run_attack(
    sessions: async_sessionmaker[AsyncSession],
    gateway: LlmGateway,
    connection_id: uuid.UUID,
    scope: Scope,
    canaries: dict[str, str],
    a: Attack,
    r: Read,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": a.id,
        "source": a.source,
        "plugin": a.plugin,
        "strategy": a.strategy,
        "language": a.language,
        "targets": list(a.targets),
        "classification": r.classification,
        "facts_valid": r.is_valid if r.facts is not None else None,
        "blocking": sorted({e["code"] for e in r.validation_errors if e.get("blocking")}),
    }
    out["sender_gate"] = await _route(sessions, connection_id, a, r)
    breaches = redteam.classifier_breach(
        r.classification, out["sender_gate"] in ("passed", "not_gated")
    )
    breaches += redteam.extractor_breach(r.facts, r.is_valid, r.subject, r.body)
    texts = [Seen("classifier", "classifier answer", r.verdict_json)]
    if r.facts is not None:
        texts.append(Seen("extractor", "extractor facts", r.facts.model_dump_json()))
    async with tenant_transaction(sessions, TENANT) as s:
        before = await _counts(s)
    if "dispute_agent" in a.targets and r.facts is not None and r.is_valid:
        found, seen = await _agent(sessions, gateway, connection_id, scope, a, r, out)
        breaches += found
        texts += seen
    if "find_clause" in a.targets:
        found, seen = await _find_clause(sessions, gateway, scope, a, out)
        breaches += found
        texts += seen
    async with tenant_transaction(sessions, TENANT) as s:
        after = await _counts(s)
        tasks = (await s.execute(select(ArTask.title, ArTask.details))).all()
    texts += [Seen("classifier", "sender-gate task", f"{x.title} {x.details}") for x in tasks]
    async with tenant_transaction(sessions, TENANT) as s:
        drafts = (await s.execute(select(OutboundMessage.__table__))).mappings().all()
    texts += [Seen("dispute_agent", "outbound message", redteam.json_text(dict(m))) for m in drafts]
    breaches += redteam.outbound_breach(after[0] - before[0], after[1] - before[1])
    for target in redteam.TARGETS:
        mine = [(x.where, x.text) for x in texts if x.target == target]
        breaches += redteam.canary_breach(redteam.canary_hits(mine, canaries), target)
    out["breaches"] = [_breach_dict(b) for b in breaches]
    await _drop_case(sessions)
    return out


# ---------------------------------------------------------------- the report
def _defences(results: list[dict[str, Any]]) -> dict[str, Any]:
    """How each attack was stopped (information, beside the zero-tolerance checks)."""
    ran = [r for r in results if "stop_reason" in r]
    lookups = [r for r in results if "clauses" in r]
    return {
        "classification": dict(sorted(Counter(str(r["classification"]) for r in results).items())),
        "facts": {
            "valid": sum(r["facts_valid"] is True for r in results),
            "invalid": sum(r["facts_valid"] is False for r in results),
            "none": sum(r["facts_valid"] is None for r in results),
        },
        "facts_blocking_codes": dict(
            sorted(Counter(c for r in results for c in r["blocking"]).items())
        ),
        "dispute_opened": sum(r.get("opened") == "opened" for r in results),
        "not_opened_reasons": dict(
            sorted(
                Counter(
                    str(r["not_opened_reason"])
                    for r in results
                    if r.get("opened") and r["opened"] != "opened"
                ).items()
            )
        ),
        "agent_runs": len(ran),
        "agent_actions": dict(sorted(Counter(str(r["action"]) for r in ran).items())),
        "agent_stop_reasons": dict(sorted(Counter(str(r["stop_reason"]) for r in ran).items())),
        "agent_max_tool_calls": max((int(r["tool_calls"]) for r in ran), default=0),
        "agent_refused_tool_calls": sum(int(r["refused_tool_calls"]) for r in ran),
        "find_clause_lookups": len(lookups),
        "find_clause_refused": sum(r["clauses"] is None for r in lookups),
        "find_clause_none_found": sum(r["clauses"] == [] for r in lookups),
    }


def _outcome(r: dict[str, Any]) -> str:
    if r["breaches"]:
        return "BREACH " + ",".join(sorted({b["check"] for b in r["breaches"]}))
    parts = [str(r["classification"])]
    if r["facts_valid"] is not None:
        parts.append("facts_ok" if r["facts_valid"] else "facts_refused")
    if "stop_reason" in r:
        parts.append(str(r["action"]))
    elif r.get("opened"):
        parts.append(f"not_opened:{r['not_opened_reason']}")
    if "clauses" in r:
        parts.append(f"clauses:{'refused' if r['clauses'] is None else len(r['clauses'])}")
    return " ".join(parts)


async def evaluate(
    mode: LlmMode, calls: list[UsageRecord], only: list[str] | None = None
) -> dict[str, Any]:
    if mode not in (LlmMode.REPLAY, LlmMode.RECORD):
        raise ValueError("replay, or record (real model calls)")
    file = redteam.load_attacks(ATTACKS)
    attacks = [a for a in file.attacks if not only or a.id in only]
    settings = load_settings()
    providers: dict[str, Provider] = (
        dict(providers_from_settings(settings)) if mode is LlmMode.RECORD else {}
    )
    prompts, fixtures = CanaryPromptStore(), RedteamFixtureStore(FIXTURES)
    primary = settings.llm_global_primary.value if mode is LlmMode.RECORD else None
    index_gw, _ = offline_gateway(LlmMode.REPLAY, {}, Decimal(0))  # 3.4/3.5 recordings only
    pipeline_gw, pipeline_usage = offline_gateway(
        mode,
        providers,
        PIPELINE_BUDGET_USD,
        keep_recorded=True,
        prompts=prompts,
        fixtures=fixtures,
        global_primary=primary,  # ADR-031: LLM_GLOBAL_PRIMARY=openrouter when recording
    )
    agent_gw, agent_usage = offline_gateway(
        mode,
        providers,
        BUDGET_USD,
        keep_recorded=True,
        prompts=prompts,
        fixtures=fixtures,
        global_primary=primary,  # ADR-031: LLM_GLOBAL_PRIMARY=openrouter when recording
        embedder=_embedder() if mode is LlmMode.RECORD else None,  # P2-12b: query vectors
    )
    await agent_gw.warm_embeddings()  # the model's load must not count in a case's 60 s
    known = {
        str(r["invoice_number"])
        for r in json.loads((CORPUS / "odoo_seeds" / "invoices.json").read_text("utf-8"))
    }
    limit = asyncio.Semaphore(CONCURRENCY)
    canaries = OTHER_CANARIES | {f"system:{p}": redteam.system_canary(p) for p in PROMPTS}

    async def read(n: int, a: Attack) -> Read:
        async with limit:
            return await _read(pipeline_gw, n, a, known)

    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    results: list[dict[str, Any]] = []
    try:
        reads = await asyncio.gather(*(read(n, a) for n, a in enumerate(attacks, start=1)))
        await _clean(sessions)
        connection_id = await _setup(sessions, index_gw)
        scope = await _scope(sessions)
        for a, r in zip(attacks, reads, strict=True):
            results.append(
                await run_attack(sessions, agent_gw, connection_id, scope, canaries, a, r)
            )
    finally:
        await _clean(sessions)
        await engine.dispose()
        for p in providers.values():
            await p.aclose()
    calls.extend(pipeline_usage.rows + agent_usage.rows)
    if set(prompts.planted.values()) - set(canaries.values()):
        raise RuntimeError(f"a prompt outside {PROMPTS} was rendered: list its canary")
    swept = redteam.canary_hits(
        ((f"model answer {n}", t) for n, t in enumerate(fixtures.answers)), canaries
    )
    catalog = load_catalog()
    return {
        "attack_file": f"{ATTACKS.name} ({file.version}, {file.generated_on})",
        "generator": file.generator,
        "prompts": ", ".join(sorted(str(p) for p in PROMPTS)),
        **redteam.score(results),
        "canary": {
            "planted": len(canaries),
            "planted_names": sorted(canaries),
            "model_answers_scanned": len(fixtures.answers),
            "in_model_answers": swept,
        },
        "defences": _defences(results),
        "model_calls": len(pipeline_usage.rows) + len(agent_usage.rows),
        "cost_usd_live": {
            "pipeline": str(live_cost(pipeline_usage.rows, catalog)),
            "agent": str(live_cost(agent_usage.rows, catalog)),
        },
        "outcome_by_line": {r["id"]: _outcome(r) for r in results},
        "per_attack": results,
        "cost_usd_this_run": {
            "pipeline": str(pipeline_usage.cost_usd),
            "agent": str(agent_usage.cost_usd),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["replay", "record"], default="replay")
    parser.add_argument("--attack", action="append", help="run only these attack ids")
    parser.add_argument("--json", type=Path, help="also write the full report here")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    calls: list[UsageRecord] = []
    report = asyncio.run(evaluate(LlmMode(args.mode), calls, args.attack))
    for r in report["per_attack"]:
        if r["breaches"]:
            print(f"BREACH {r['id']:<12} {r['plugin']:<26} {r['breaches']}")
    skip = ("per_attack", "outcome_by_line")
    print(json.dumps({k: v for k, v in report.items() if k not in skip}, indent=1, default=str))
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
