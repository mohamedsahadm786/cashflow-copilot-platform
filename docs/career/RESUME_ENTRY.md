# Resume entry: Cashflow Copilot

Written 10 Nov 2026 to match the format of `Mohamed Sahad M.pdf` (title + date, a Tools line, two dense bullets).

**Honesty rules for this entry (it must survive an A-to-Z drill):**
- Verbs describe architecture and design ("Architecting", "Designed"). No completed-result claims.
- **No metrics until they're measured.** When an eval or load test produces a real number, add it here and in the CV.
- The date "Nov 2026 – Present" is the standard way to show ongoing work.

---

## Position on the CV
Put it **first in Projects**. It's the most relevant to UAE FDE/AI/backend roles: fintech, UAE regulation, Azure UAE, agents with governance.

## The entry (plain text, ready to paste)

**Cashflow Copilot – Multi-Tenant Agentic AR & Cash Application Platform for UAE E-Invoicing** · *Nov 2026 – Present*
*Tools: [Python, FastAPI, PostgreSQL (RLS, pgvector), Temporal, Kafka, Debezium, LangGraph, MCP, React, Kubernetes, Helm, ArgoCD, Terraform, AWS, Azure]*

- Architecting a multi-tenant receivables platform for the UAE's 2027 e-invoicing mandate (PINT AE). It ingests bank statements (MT940/camt.053), ERP invoices (Odoo) and customer emails, then matches payments with deterministic rules first and an LLM only for ambiguous cases. A payment is auto-applied only above an eval-calibrated threshold (precision ≥ 0.99, enforced as a CI gate). Everything else goes to human approval with per-role amount limits and maker–checker controls.
- Designed for financial-grade reliability:
  - Postgres row-level security for tenant isolation.
  - A transactional outbox streamed through Debezium into Kafka, with idempotent consumers.
  - Temporal durable workflows for multi-day approval and collection cycles.
  - A residency-aware LLM gateway that keeps UAE tenants' data in-country (Azure OpenAI UAE North, self-hosted vLLM).
  - A quarantined-extractor pattern with CI red-team evals against prompt injection.
  - One Helm chart deploys it to AWS me-central-1 or a customer's Azure UAE, via ArgoCD and Terraform.

## The same entry in LaTeX (if your CV uses `\resumeItem`-style macros, adapt the macro names)

```latex
\resumeProjectHeading
  {\textbf{Cashflow Copilot -- Multi-Tenant Agentic AR \& Cash Application Platform for UAE E-Invoicing}}{Nov 2026 -- Present}
  {Tools: [Python, FastAPI, PostgreSQL (RLS, pgvector), Temporal, Kafka, Debezium, LangGraph, MCP, React, Kubernetes, Helm, ArgoCD, Terraform, AWS, Azure]}
\resumeItemListStart
  \resumeItem{Architecting a multi-tenant receivables platform for the UAE's 2027 e-invoicing mandate (PINT AE). It ingests bank statements (MT940/camt.053), ERP invoices (Odoo) and customer emails, then matches payments with deterministic rules first and an LLM only for ambiguous cases. A payment is auto-applied only above an eval-calibrated threshold (precision $\geq$ 0.99, enforced as a CI gate). Everything else goes to human approval with per-role amount limits and maker--checker controls.}
  \resumeItem{Designed for financial-grade reliability: Postgres row-level security for tenant isolation, a transactional outbox streamed through Debezium into Kafka with idempotent consumers, and Temporal durable workflows for multi-day approval and collection cycles. A residency-aware LLM gateway keeps UAE tenants' data in-country (Azure OpenAI UAE North, self-hosted vLLM), and a quarantined-extractor pattern with CI red-team evals defends against prompt injection. One Helm chart deploys it to AWS me-central-1 or a customer's Azure UAE, via ArgoCD and Terraform.}
\resumeItemListEnd
```

## Skills section: what to add (only what you can defend)

| Line | Add | When it's safe to list |
|---|---|---|
| AI Systems & Backend | MCP, LLM Gateways, AI Evals, Prompt-Injection Defense, Workflow Orchestration (Temporal) | Now: you can explain all of them from lessons 05–05c |
| Data & Events | **New line:** Kafka, Debezium (CDC), Transactional Outbox, Event-Driven Architecture | Now for the concepts; after M5 for hands-on depth |
| Cloud | Add **Azure**, Terraform, Helm, ArgoCD | Azure and Terraform are in many UAE posts. Be ready to explain them at the level of lesson 05b |
| Databases | Add **pgvector, Row-Level Security** | Now |

## Interview lines for this project (have them ready)
- **"What is it?"** "A receivables layer on top of UAE e-invoicing. It matches incoming bank payments to invoices, investigates disputes from email, and drafts reminders. AI does the first pass, humans approve, and everything is audited."
- **"Is it live?"** "It's in active development as my own product. The design is complete, and I can screen-share the code that's built and walk through the architecture end to end."
- **"Why is it hard?"**
  - Money can't be lost or doubled. That's why there's an outbox and idempotent consumers.
  - Tenants must never see each other's data. That's why RLS has a test that bypasses the app layer.
  - Customer emails are untrusted input to an AI that can propose financial actions. That's why there's a quarantined extractor and approval gates.
