"""The dispute agent's five read-only tools (phase 3.6, BLUEPRINT 14 layer 3).

    get_invoice(invoice_ref)          the invoice's fields and lines: THIS customer's only
    get_einvoice_status(invoice_ref)  its e-invoice clearance status (unknown until 4.3)
    find_clause(question)             3.5's PageIndex lookup, the customer fixed by code
    find_similar_cases(query)         3.4's hybrid search, past disputes of this customer
    get_group_exposure()              the customer's group: open AR and open disputes

**Read-only**: no tool writes anything but its own evidence and audit rows. Nothing here can
send, credit, approve or change a status.

**Every argument is validated in code** (a Pydantic model per tool, `extra="forbid"`; the
provider's strict tool use already holds the model to the schema, this holds it again) and
**scoped to the tenant AND this dispute's customer**: the customer id and the invoice list
come from the dispute row, never from the model. An invoice of another customer is refused
with the same answer as one that doesn't exist, so the refusal says nothing about other
customers. The model writes `find_clause`'s question and `find_similar_cases`' query
itself, from what it was shown: validated facts only (the case never holds email text), so
these texts are model words about checked facts; both are capped (500 / 200 characters).

**Every result becomes evidence**: one `dispute_evidence` row per thing the model was
shown (a clause, a past dispute, the invoice's fields, the e-invoice status, the group
exposure), named by a handle (`E1`, `E2` ...) that the model sees and must cite. The
excerpt is taken from the TRUSTED source only: the contract's own text or our structured
fields, never an email. Each tool call, refused or not, is one `audit_log` row (actor
`agent`) in the same transaction as its evidence.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cashflow.audit import log as audit
from cashflow.db.enums import ActorType, DocumentKind, EmbeddingSource, EvidenceKind
from cashflow.db.models.access import Tenant
from cashflow.db.models.customers import Invoice, InvoiceLine
from cashflow.db.models.search import DisputeEvidence
from cashflow.disputes.case import DisputeCase
from cashflow.documents import lookup
from cashflow.invoices.numbering import fits
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.providers import ToolSpec
from cashflow.llm.schemas import normalise_invoice_ref
from cashflow.llm.types import SchemaError
from cashflow.search import hybrid
from cashflow.tenancy.context import tenant_transaction

QUESTION_MAX_CHARS = lookup.QUESTION_MAX_CHARS  # 500, as 3.5's lookup caps it
QUERY_MAX_CHARS = 200
log = logging.getLogger(__name__)
SIMILAR_K = 5
EXCERPT_MAX = 2000  # the column's cap
CLAUSE_TEXT_TO_MODEL = 1500  # characters of a clause's text the model reads (cost cap)
SimilarMode = Literal["hybrid", "fts"]
KIND_SHOWN = {DocumentKind.MSA: "customer contract", DocumentKind.POLICY: "company policy"}
# `find_similar_cases` runs 3.4's **hybrid** search (P2-12b, 21 Dec 2026): bge-m3 vectors
# (pgvector, cosine) + Postgres full text, fused by RRF. 3.6 shipped full text only because
# the laptop that recorded it couldn't load bge-m3 next to Postgres; the EKS worker-agents run
# the embed image (LOCAL_EMBEDDINGS=true), so every dispute has its vector there. A process
# with no embedding model (`gateway.can_embed` false: the laptop's LOCAL_EMBEDDINGS=false)
# falls back to full text instead of failing (logged).
SIMILAR_CASES_MODE: SimilarMode = "hybrid"
# Statuses of a dispute that is still open (counted in a group's exposure).
OPEN_STATUSES = ("open", "investigating", "recommended", "awaiting_controller", "approved")


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class InvoiceArgs(_Args):
    invoice_ref: str = Field(min_length=1, max_length=40)


class QuestionArgs(_Args):
    question: str = Field(min_length=1, max_length=QUESTION_MAX_CHARS)


class QueryArgs(_Args):
    query: str = Field(min_length=1, max_length=QUERY_MAX_CHARS)


class NoArgs(_Args):
    pass


def _closed(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "get_invoice",
        "Our ERP record of one of this customer's invoices: dates, total, open amount, status "
        "and lines (description, quantity, unit price, line total). Only this customer's "
        "invoices can be read.",
        _closed({"invoice_ref": {"type": "string", "description": "e.g. INV-2026-0076"}}),
    ),
    ToolSpec(
        "get_einvoice_status",
        "The e-invoice clearance status of one of this customer's invoices (accepted, "
        "rejected, or unknown when it is not tracked).",
        _closed({"invoice_ref": {"type": "string", "description": "e.g. INV-2026-0076"}}),
    ),
    ToolSpec(
        "find_clause",
        "Find the sections of this customer's contract (MSA) and of our company policies that "
        "answer a question, best first, with at least one try at each; returns each "
        "section's kind (customer contract or company policy), number, title and text. "
        "Where both cover a term agreed with this customer (a claim window, credit terms), "
        "the customer contract applies. Ask about one topic per call, in plain words (at "
        "most 500 characters).",
        _closed({"question": {"type": "string"}}),
    ),
    ToolSpec(
        "find_similar_cases",
        "Past disputes of this customer similar to the query: claim type, outcome, claimed "
        "and resolved amounts, dates. Structured fields only (at most 200 characters).",
        _closed({"query": {"type": "string"}}),
    ),
    ToolSpec(
        "get_group_exposure",
        "The customer's group (parent and subsidiaries): each member's open receivables and "
        "open disputes, the group totals, and group_exposure_flag = true when the group's "
        "open disputed amount, this dispute included, is above the highest credit-note "
        "approval limit.",
        _closed({}),
    ),
)
ARGS: dict[str, type[_Args]] = {
    "get_invoice": InvoiceArgs,
    "get_einvoice_status": InvoiceArgs,
    "find_clause": QuestionArgs,
    "find_similar_cases": QueryArgs,
    "get_group_exposure": NoArgs,
}


@dataclass(frozen=True, slots=True)
class Evidence:
    handle: str
    row_id: uuid.UUID
    kind: EvidenceKind
    ref: str


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    content: str  # JSON for the model
    is_error: bool
    evidence: tuple[Evidence, ...] = ()
    group_exposure_flag: bool | None = None


@dataclass(frozen=True, slots=True)
class _Found:
    kind: EvidenceKind
    ref: str
    ref_id: uuid.UUID | None
    excerpt: str
    score: Decimal | None
    shown: dict[str, Any]  # what the model reads about it (the handle is added)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


_GROUP = text(
    """
    WITH RECURSIVE up AS (
        SELECT id, parent_customer_id, 0 AS depth FROM customers WHERE id = :customer
        UNION ALL
        SELECT c.id, c.parent_customer_id, up.depth + 1
        FROM customers c JOIN up ON c.id = up.parent_customer_id
        WHERE up.depth < 10
    ),
    root AS (SELECT id FROM up ORDER BY depth DESC LIMIT 1),
    down AS (
        SELECT c.id, 0 AS depth FROM customers c JOIN root ON c.id = root.id
        UNION ALL
        SELECT c.id, down.depth + 1
        FROM customers c JOIN down ON c.parent_customer_id = down.id
        WHERE down.depth < 10
    )
    SELECT c.id, c.name, c.parent_customer_id, (c.id = (SELECT id FROM root)) AS is_root,
        coalesce((SELECT sum(i.open_amount) FROM invoices i
                  WHERE i.customer_id = c.id AND i.status IN ('open', 'partially_paid')), 0)
            AS open_ar,
        (SELECT count(*) FROM disputes d
         WHERE d.customer_id = c.id AND d.status IN :open) AS open_disputes,
        coalesce((SELECT sum(d.claimed_amount) FROM disputes d
                  WHERE d.customer_id = c.id AND d.status IN :open), 0) AS open_disputed
    FROM customers c JOIN (SELECT DISTINCT id FROM down) g ON g.id = c.id
    ORDER BY is_root DESC, c.name
    """
).bindparams(bindparam("open", expanding=True))


@dataclass
class DisputeTools:
    """The tools of one agent run over one dispute. `run_id` names the run's evidence."""

    sessions: async_sessionmaker[AsyncSession]
    gateway: LlmGateway
    tenant_id: uuid.UUID
    case: DisputeCase
    run_id: uuid.UUID
    workflow_id: str | None = None
    similar_mode: SimilarMode = SIMILAR_CASES_MODE
    evidence: list[Evidence] = field(default_factory=list)
    calls: int = 0

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return TOOL_SPECS

    async def run(self, name: str, raw_args: Any) -> ToolOutcome:
        """One tool call: validate, run, store its evidence + audit row, answer the model."""
        self.calls += 1
        handlers: dict[str, Callable[[Any], Awaitable[list[_Found] | ToolOutcome]]] = {
            "get_invoice": self._get_invoice,
            "get_einvoice_status": self._get_einvoice_status,
            "find_clause": self._find_clause,
            "find_similar_cases": self._find_similar_cases,
            "get_group_exposure": self._get_group_exposure,
        }
        model = ARGS.get(name)
        if model is None:
            return await self._refuse(name, {}, f"there is no tool named {name!r}")
        args_dict = dict(raw_args) if isinstance(raw_args, dict) else {}
        try:
            args = model.model_validate(raw_args)
        except ValidationError as exc:
            where = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}"
                for e in exc.errors(include_input=False, include_url=False)
            )
            return await self._refuse(name, args_dict, f"invalid arguments: {where}"[:300])
        found = await handlers[name](args)
        if isinstance(found, ToolOutcome):
            return found
        return await self._store(name, args.model_dump(), found)

    # ------------------------------------------------------------ the five tools
    @staticmethod
    def _ref(value: str, pattern: str) -> str | None:
        """The agent's argument as one of the tenant's invoice numbers (upper case, no spaces,
        ASCII digits; then the tenant's own format, P2-17), or None."""
        ref = normalise_invoice_ref(value)
        return ref if isinstance(ref, str) and fits(ref, pattern) else None

    async def _customer_invoice(self, s: AsyncSession, value: str) -> Invoice | None:
        pattern = (await s.execute(select(Tenant.invoice_number_pattern))).scalar_one()
        ref = self._ref(value, pattern)
        if ref is None:
            return None
        return (
            await s.execute(
                select(Invoice).where(
                    Invoice.number == ref, Invoice.customer_id == self.case.customer_id
                )
            )
        ).scalar_one_or_none()

    async def _get_invoice(self, args: InvoiceArgs) -> list[_Found] | ToolOutcome:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            inv = await self._customer_invoice(s, args.invoice_ref)
            if inv is None:
                return await self._refuse_in(s, "get_invoice", args.model_dump(), _NOT_THEIRS)
            lines = (
                await s.scalars(
                    select(InvoiceLine)
                    .where(InvoiceLine.invoice_id == inv.id)
                    .order_by(InvoiceLine.line_no)
                )
            ).all()
        fields = {
            "invoice_number": inv.number,
            "issue_date": inv.issue_date.isoformat(),
            "due_date": inv.due_date.isoformat(),
            "currency": inv.currency,
            "total_amount": str(inv.total_amount),
            "open_amount": str(inv.open_amount),
            "status": inv.status.value,
            "lines": [
                {
                    "line_no": ln.line_no,
                    "description": ln.description[:200],
                    "quantity": str(ln.quantity.normalize()),
                    "unit_price": str(ln.unit_price),
                    "line_total": str(ln.line_total),
                }
                for ln in lines[:30]
            ],
        }
        return [_Found(EvidenceKind.INVOICE_FACT, inv.number, inv.id, _json(fields), None, fields)]

    async def _get_einvoice_status(self, args: InvoiceArgs) -> list[_Found] | ToolOutcome:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            inv = await self._customer_invoice(s, args.invoice_ref)
            if inv is None:
                return await self._refuse_in(
                    s, "get_einvoice_status", args.model_dump(), _NOT_THEIRS
                )
        # No e-invoice status is stored yet (the ASP's MLS feed is phase 4.3): an honest
        # "unknown", never a guessed "accepted".
        fields = {
            "invoice_number": inv.number,
            "status": "unknown",
            "reason": "e-invoice clearance status is not tracked yet",
        }
        return [
            _Found(EvidenceKind.EINVOICE_STATUS, inv.number, inv.id, _json(fields), None, fields)
        ]

    async def _find_clause(self, args: QuestionArgs) -> list[_Found] | ToolOutcome:
        try:
            result = await lookup.find_clause(
                self.sessions,
                self.gateway,
                self.tenant_id,
                self.case.customer_id,  # fixed by code: this customer's MSA + our policies
                args.question,
                workflow_id=self.workflow_id,
            )
        except (ValueError, SchemaError) as exc:  # a blank question; no valid navigation
            why = "the question is empty" if isinstance(exc, ValueError) else "no valid answer"
            return await self._refuse("find_clause", args.model_dump(), why)
        found = []
        for c in result.clauses:
            ref = f"{c.document_title} §{c.section_no}"[:200]
            body = " ".join(c.text.split())
            shown = {
                "kind": KIND_SHOWN[c.kind],  # P2-11b: which one applies to customer terms
                "document": c.document_title,
                "section": c.section_no,
                "title": c.title,
                "pages": f"{c.page_start}-{c.page_end}",
                "text": body[:CLAUSE_TEXT_TO_MODEL],
            }
            found.append(
                _Found(EvidenceKind.CLAUSE, ref, c.document_id, body[:EXCERPT_MAX], None, shown)
            )
        return found

    def _similar_mode(self) -> SimilarMode:
        """Hybrid where a query vector can be made; full text in a process without a model."""
        if self.similar_mode == "hybrid" and not self.gateway.can_embed:
            log.info("find_similar_cases: no embedding model here, full-text search only")
            return "fts"
        return self.similar_mode

    async def _find_similar_cases(self, args: QueryArgs) -> list[_Found] | ToolOutcome:
        hits = await hybrid.search(
            self.sessions,
            self.gateway,
            self.tenant_id,
            args.query,
            (EmbeddingSource.DISPUTE,),
            k=SIMILAR_K,
            mode=self._similar_mode(),
            # P2-13: only this customer's disputes, inside both searches (not after a top 20
            # of the whole tenant, where other customers' cases could crowd them out)
            of=hybrid.OfCustomer(self.case.customer_id, (self.case.dispute_id,)),
        )
        found = []
        for h in hits:
            d = h.item
            if not isinstance(d, hybrid.DisputeHit):
                continue
            if d.customer_id != self.case.customer_id or d.id == self.case.dispute_id:
                continue  # defence in depth: the query is already scoped (P2-13)
            fields = {
                "ref": d.ref,
                "invoice_number": d.invoice_number,
                "claim_type": d.claim_type.value,
                "status": d.status.value,
                "outcome": None if d.outcome is None else d.outcome.value,
                "claimed_amount": _money(d.claimed_amount),
                "resolved_amount": _money(d.resolved_amount),
                "opened_on": d.opened_on.isoformat(),
                "resolved_on": None if d.resolved_on is None else d.resolved_on.isoformat(),
            }
            score = Decimal(str(h.score)).quantize(Decimal("0.000001"))
            found.append(
                _Found(EvidenceKind.SIMILAR_CASE, d.ref, d.id, _json(fields), score, fields)
            )
            if len(found) == SIMILAR_K:
                break
        return found

    async def _get_group_exposure(self, args: NoArgs) -> list[_Found] | ToolOutcome:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            rows = (
                await s.execute(
                    _GROUP, {"customer": self.case.customer_id, "open": list(OPEN_STATUSES)}
                )
            ).all()
        members = [
            {
                "name": r.name,
                "role": "parent" if r.is_root and len(rows) > 1 else "member",
                "this_customer": r.id == self.case.customer_id,
                "open_receivables": str(r.open_ar),
                "open_disputes": int(r.open_disputes),
                "open_disputed_amount": str(r.open_disputed),
            }
            for r in rows
        ]
        disputed = sum((Decimal(r.open_disputed) for r in rows), Decimal(0))
        highest = self.case.highest_limit
        # Above the highest limit, nobody approves in the app (BLUEPRINT 7 rule 3); a group's
        # claims count together (Credit Policy §3: exposure is set at the group level).
        flag = highest is not None and disputed > highest
        fields = {
            "in_a_group": len(rows) > 1,
            "members": members,
            "group_open_receivables": str(sum((Decimal(r.open_ar) for r in rows), Decimal(0))),
            "group_open_disputed_amount": str(disputed),
            "highest_credit_note_limit": _money(highest),
            "group_exposure_flag": flag,
        }
        root = next((r for r in rows if r.is_root), None)
        ref = (root.name if root is not None else self.case.customer_name)[:200]
        out = [
            _Found(
                EvidenceKind.GROUP_EXPOSURE,
                ref,
                root.id if root is not None else self.case.customer_id,
                _json(fields),
                None,
                fields,
            )
        ]
        return out

    # ------------------------------------------------------------ evidence + audit
    async def _store(self, tool: str, args: dict[str, Any], found: list[_Found]) -> ToolOutcome:
        shown: list[dict[str, Any]] = []
        made: list[Evidence] = []
        flag: bool | None = None
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            for f in found:
                handle = f"E{len(self.evidence) + len(made) + 1}"
                row = DisputeEvidence(
                    tenant_id=self.tenant_id,
                    dispute_id=self.case.dispute_id,
                    run_id=self.run_id,
                    handle=handle,
                    kind=f.kind,
                    tool=tool,
                    ref_id=f.ref_id,
                    ref=f.ref,
                    excerpt=f.excerpt[:EXCERPT_MAX],
                    score=f.score,
                )
                s.add(row)
                await s.flush()
                made.append(Evidence(handle, row.id, f.kind, f.ref))
                shown.append({"evidence_id": handle, **f.shown})
                if f.kind is EvidenceKind.GROUP_EXPOSURE:
                    flag = bool(f.shown.get("group_exposure_flag"))
            await self._audit(
                s, tool, args, "ok", [{"handle": e.handle, "ref": e.ref} for e in made]
            )
        self.evidence.extend(made)
        if not shown:
            content = _json({"results": [], "note": "nothing found"})
        else:
            content = _json({"results": shown})
        return ToolOutcome(content, False, tuple(made), flag)

    async def _refuse(self, tool: str, args: dict[str, Any], why: str) -> ToolOutcome:
        async with tenant_transaction(self.sessions, self.tenant_id) as s:
            return await self._refuse_in(s, tool, args, why)

    async def _refuse_in(
        self, s: AsyncSession, tool: str, args: dict[str, Any], why: str
    ) -> ToolOutcome:
        await self._audit(s, tool, args, "refused", [], why)
        return ToolOutcome(_json({"error": why}), True)

    async def _audit(
        self,
        s: AsyncSession,
        tool: str,
        args: dict[str, Any],
        outcome: str,
        evidence: list[dict[str, str]],
        why: str | None = None,
    ) -> None:
        await audit.append(
            s,
            tenant_id=self.tenant_id,
            actor_type=ActorType.AGENT,
            actor_id=None,
            action="dispute.tool_called",
            subject_type="dispute",
            subject_id=self.case.dispute_id,
            details={
                "tool": tool[:50],
                # The model's arguments, cut: an invoice number, or its own question.
                "arguments": {k: str(v)[:QUESTION_MAX_CHARS] for k, v in list(args.items())[:3]},
                "outcome": outcome,
                "reason": why,
                "evidence": evidence,
                "run_id": str(self.run_id),
            },
        )


_NOT_THEIRS = "not an invoice of this customer"
