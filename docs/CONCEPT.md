# Cashflow Copilot: the 2027 concept

Status: **decided 1 Nov 2026**. This replaces the April 2026 concept, which is kept in `docs/archive/2026-04/`.
Evidence for every claim is in `docs/RESEARCH_2026-11.md` (sections A–H).

---

## 1. One sentence

**E-invoicing-native receivables and cash application for UAE mid-market companies, deployable into the customer's own AWS or Azure UAE cloud, with AI agents that do the first pass and humans who approve every action.**

## 2. The problem we solve

- UAE B2B sellers wait too long for cash. Atradius found **58% of credit sales paid late** (2025). The 2026 edition says roughly 2 in 5 invoices. PwC puts **Middle East DSO at about 81 days**.
- AR teams spend 2–4 hours a day copying data between the ERP, the bank file, the mailbox and the CRM.
- **From 2027 every UAE B2B invoice becomes structured data.** The e-invoicing mandate (Peppol PINT AE) goes live on these dates:
  - **1 Jan 2027** for firms with revenue of AED 50M or more
  - **1 Jul 2027** for smaller firms
- The e-invoicing network confirms an invoice was *delivered and accepted*. It does not chase or match the *money*.
  - The research could not find any "paid" status message in PINT AE. This is still unconfirmed; phase 0.3 checks it in the spec.

## 3. What the product does

| Capability | What happens | Human control |
|---|---|---|
| **E-invoice intake** | Reads PINT AE invoices and the accept/reject messages (MLS) from the customer's ASP. A rejected invoice becomes an AR task immediately. | Analyst sees rejections in a queue |
| **Cash application** | Parses bank files (MT940, camt.053, CSV), matches each line to open invoices using rules first, then the LLM for ambiguous references, and gives every match a confidence score. | Auto-apply only above a tenant-set threshold (default 0.95). Everything else goes to the review queue. |
| **Dispute triage** | Reads customer emails safely: a model with **no tools** extracts typed fields first. It then checks the contract clause (PageIndex), similar past disputes (pgvector) and invoice/e-invoice status (SQL), and recommends an action with citations. | Analyst approves. Above the amount limit, the controller must approve as well. |
| **Collections workflows** | One durable workflow per overdue invoice: schedule, draft (Arabic or English), wait for approval, send, wait, then escalate. It survives crashes and can wait for days. | Every outbound email needs an approval. Recipients must be on an allowlist. |
| **AR copilot (MCP + chat)** | Read tools (aging, disputes, invoice status) plus write tools gated behind approvals, exposed as a secure MCP server so Claude or ChatGPT can work with a tenant's receivables. | OAuth scopes per tool. All writes need approval. |
| **Cash analytics** | DSO, aging and a cash-in forecast built from the event stream in a small lakehouse. | Read-only |

**Users:** AR analyst, controller, CFO (viewer), tenant admin, and platform admin/support.
**Systems we connect:**
- Odoo first, with SAP Business One and Dynamics 365 Business Central designed through the same connector interface
- The ASP e-invoice feed (simulated, since we are not an ASP)
- Bank files
- Gmail / Microsoft 365
- Salesforce CRM (phase 4.0, ADR-021): account owner, customer tier and open deals shape dunning tone and "sales hold". The product still runs on the ERP alone.

## 4. Why this, and not something else

Five concepts were scored for hiring signal, sellability, buildability and tech fit (research section E):

| Concept | Score |
|---|---|
| **AR cash layer on e-invoicing** | **17/20, chosen** |
| Sovereign LLM gateway | 16 (absorbed as our deployment layer) |
| Healthcare claims | 15 (needs too much domain expertise; good later job target) |
| AML/KYC for DNFBPs | 13 |
| Customs documents | 12 |

## 5. Positioning and go-to-market (the "sell it" bird)

- **Don't become an ASP.** There are about 70–80 of them, and the ERP vendors are already ASPs.
- **Sell through ASPs and ERP partners** (most of the small ones have no AR product): "you sell e-invoicing; we turn that feed into cash." A white-label or bundled offer.
- **Target customer:** UAE mid-market (AED 20–250M revenue) running SAP B1, Dynamics BC or Odoo, with a 2–10 person finance team.
- **Deployment tiers:**
  1. Shared SaaS
  2. UAE-resident SaaS (managed in-country LLMs)
  3. **Dedicated deployment in the customer's own AWS/Azure UAE account** (BYOC), with a self-hosted model option
- **Pricing hypothesis (to validate):** per-entity subscription plus a per-invoice volume fee. Partners get a margin.
- **Validation before claiming anything:**
  - 10 finance-controller interviews and 2 ASP conversations (Track B in the build plan)
  - one design partner using it on real or anonymised data

## 6. Why the heavy stack is justified (backtested)

Each heavy component gets an ADR in `docs/DECISIONS.md` with the alternative and its **removal trigger**.

| Component | Business reason | Evidence | Verdict |
|---|---|---|---|
| Terraform for AWS + Azure UAE | **Cross-cloud DR inside the UAE.** In March 2026, drone strikes took out 2 of 3 AWS me-central-1 zones, and AWS told customers to leave the region. Azure UAE North is the only in-country fallback. Also BYOC for regulated buyers. The UAE job market splits 29 AWS / 30 Azure. | Research F(b), G | **Justified** |
| Kubernetes + Helm + ArgoCD | To install the same product into many customer clouds, it has to be packaged once and deployed the same way everywhere. Kubernetes appears in 100% of the DevOps posts sampled, and Helm/ArgoCD in a third of senior ones. | F(b), G | **Justified by BYOC.** Compose stays the simple path. |
| CI/CD with OIDC, cosign, SBOM, Kyverno | Finance buyers' security questionnaires ask for exactly this. CI/CD appears in 87% of DevOps posts. | F(d), G | **Strong** |
| Kafka + Debezium (outbox CDC) | Financial postings need exactly-once, auditable, replayable delivery, and the same stream feeds analytics. **Volume alone does not require Kafka.** A Postgres-only mode is kept, and the ADR states the volume at which Kafka becomes necessary. | F(c), H | **Pattern justified; scale is not.** Stated honestly. |
| Iceberg + dbt + DuckDB (lakehouse) | DSO and cash-forecast analytics without loading the OLTP database. This is the data-engineering lane: Kafka appears in 36% of data posts. | F(c), G | **Thin demo, labelled as extensibility** |
| vLLM on GPU Kubernetes | **Residency tiers.** Most tenants are fine with in-country managed models (Core42 Compass, Azure UAE North Regional, OCI Abu Dhabi). Regulated tenants (banks, government) can require self-hosting. Claude is not available in-country. vLLM is one gateway tier that scales to zero. It is never left running. | F(a), G | **One tier, not a requirement** |
| Temporal (durable execution) | Collections and disputes wait days for humans and must survive crashes. Celery handles this poorly. | C | **Strong** |
| MCP server | Customers' AI assistants work with their receivables. MCP is named in 17–25% of UAE FDE/AI posts and is new in 2026. | C, G | **Strong** |
| Bilingual fine-tune (Arabic + English) | UAE B2B correspondence is bilingual and global tools ignore this. It ships only if it beats a frontier-prompted baseline on cost at equal quality. The result is reported honestly either way. | C | **Experiment with a pre-registered success bar** |

## 7. Backtest: does this hit all three birds?

| Bird | Test | Evidence | Result |
|---|---|---|---|
| **1. Learn senior skills** | Does it force real use of Kafka, Kubernetes, Terraform, CI/CD, vLLM, AWS and Azure, agents and evals? | Every item in section 6 has a real job | ✅ |
| **2. Recruiters want to hire** | Does it match what UAE posts reward? | Table stakes: Python, CI/CD, Kubernetes, RAG, LangGraph, cloud. Differentiators: evals, MCP, self-hosted LLM, GitOps, UAE compliance (G). FDE-shaped: real integrations, messy data, human review, a customer write-up (D). | ✅ **if** evals, ADRs and the case study are done, not just the code |
| | Does it avoid the "resume padding" trap? | Simple profile kept, ADRs with removal triggers, chaos drill, cost table, external validation (H) | ✅ by design. This needs discipline. |
| **3. Pitch and sell** | Is there a hard trigger? | E-invoicing go-live dates in 2027 | ✅ |
| | Is there real pain? | 58% paid late, DSO about 81 days | ✅ |
| | Is there a channel? | ASPs without AR products | ⚠️ hypothesis, validate in Track B |
| | Can bigger players simply bundle it in? | Zoho, Tally, SAP, Alaan, Wio could | ⚠️ the main risk. Answer: a UAE-specific edge (bank formats, bilingual, BYOC residency) plus the ASP channel. |

## 8. Risks we accept, and how we watch them

1. ~~**PINT AE may carry payment status after all.**~~ **Checked in phase 0.3 (10 Nov 2026):** it doesn't, reliably. The mandated MLS is technical only (AB/AP/RE). The optional Peppol Invoice Response has `PD` = payment *initiated*. Bank matching stays the truth; `PD`/`UQ` become extra signals (`docs/discovery/pint-ae-notes.md`). Remaining risk: if buyers start sending `PD` widely, it becomes stronger matching evidence. That makes the product better, not obsolete.
2. **Platforms bundle AR features.** Stay narrow and UAE-specific, and sell through partners.
3. **Scope stall** (it happened once already).
   - Every milestone ends in something demoable.
   - Milestones 1–3 are already interview-ready on their own.
   - The heavy infrastructure comes after the product works.
4. **Laptop limits** (8 GB RAM, no GPU). Work in profiles, use k3d for Kubernetes work, cloud only for demo sessions, GPU only on demand.
5. **Cloud cost.** Run `terraform destroy` after every demo, with budget alerts at $10 / $40 / $80 of gross spend (6.5b as built in eu-north-1: ~$2.92/month kept + ~$2.72-3.33 per 6-hour demo session; synthetic data only in Stockholm, UAE customers in me-central-1).
6. **Gulf hiring runs on networks** (research H). Track B builds the network in parallel: interviews, meetups, articles.

## 9. What changed from the April 2026 plan

**Removed:**
- MongoDB, Neo4j, Qdrant
- LlamaIndex, GPTCache
- Celery (replaced by Temporal)
- GraphQL/Apollo
- K3s on one EC2
- DPO on Llama 3.1 8B (replaced by a bilingual fine-tune experiment)
- gpt-4o models

**Added:**
- E-invoice intake (PINT AE)
- Temporal
- Outbox → Debezium CDC
- Lakehouse
- MCP server
- Residency-tiered LLM gateway
- Quarantined email extraction
- Calibrated evals and red-teaming
- Helm, ArgoCD, Terraform for AWS + Azure, supply-chain security
- Cross-cloud DR
- ADRs, a case study and customer discovery

**Kept:**
- The domain and the demo corpus
- FastAPI, Postgres, Redis, PageIndex (LangGraph was dropped in 3.6 for our own bounded tool loop inside a Temporal activity, ADR-026)
- React
- Langfuse and the Prometheus/Grafana/Loki stack
- Multi-tenancy with RLS
- Human-in-the-loop
- The 5433 port and CPU-only local rules
