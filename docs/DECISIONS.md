# Architecture Decision Records (ADRs)

Each record covers one decision: the context, the choice, the alternatives considered, the consequences, and the **removal trigger** (what would make us undo it).
Interviewers will ask "why X?" about every component. The answer is here.

Status values: `Accepted`, `Proposed`, `Superseded`.

---

## ADR-001: Product concept, an e-invoicing-native AR cash layer
- **Status:** Accepted (1 Nov 2026)
- **Context:**
  - UAE e-invoicing goes live in 2027.
  - Late payment is widespread (58%) and DSO is about 81 days.
  - Five concepts were scored (research E).
- **Decision:** Build receivables, cash application, disputes and collections on top of e-invoice and bank data. Sell through ASPs and ERP partners. See `docs/CONCEPT.md`.
- **Alternatives:**
  - A sovereign LLM gateway (absorbed as our deployment layer).
  - Healthcare claims (needs too much domain expertise).
  - AML/KYC (small buyers, little funding).
  - Customs documents (crowded).
- **Removal trigger:** Track B interviews (10 controllers, 2 ASPs) show no willingness to pay, or show that AR is already bundled by their ERP or ASP.

## ADR-002: Python FastAPI monolith with clear modules, not microservices
- **Status:** Accepted
- **Decision:**
  - One backend codebase (`backend/`) with internal modules: connectors, ledger, cash, disputes, collections, llm, mcp.
  - It runs as separate **processes**: API, Temporal workers, consumers.
  - It deploys as several Kubernetes Deployments built from the same image.
- **Why:** One person can't operate 10 services. Separate processes still give independent scaling, which is the part interviewers care about.
- **Alternatives:** Microservices per domain (resume-driven, research H), or Go for the hot paths.
- **Removal trigger:** One module needs a different scaling profile or language. The first candidate is bank-file ingestion written in Go (backend posts use Go 50% of the time, research G). That would be its own ADR.

## ADR-003: Postgres as the system of record, with pgvector, RLS and JSONB
- **Status:** Accepted
- **Decision:** Postgres 16+ holds everything transactional:
  - pgvector for similarity search
  - Postgres full-text search for hybrid retrieval
  - JSONB for raw payloads and agent traces
  - Row-Level Security for tenant isolation
- **Alternatives:** Qdrant, MongoDB, Neo4j. All three were dropped. Each added a separate tenancy model and something extra to operate, for under 10M vectors and plainly relational data.
- **Removal trigger:** Vectors exceed about 20M per tenant, or p95 vector-query latency exceeds 150 ms after tuning. Then evaluate pgvectorscale first, Qdrant second.

## ADR-004: Multi-tenancy uses a pool model plus RLS, with a silo option
- **Status:** Accepted
- **Decision:**
  - Shared SaaS uses a shared database. Every row has a `tenant_id`, enforced by RLS: `SET app.tenant_id` per transaction, and policies on every table.
  - **Silo (BYOC)** = the same Helm chart installed as a dedicated deployment in the customer's own cloud.
- **Why:** The pool model is cheap and scales to many tenants. The silo model answers residency and regulated buyers. Both run identical code.
- **Must prove:** a test that bypasses the application layer and shows RLS still blocks cross-tenant reads (interview question 6).

## ADR-005: Temporal for long-running workflows; drop Celery
- **Status:** Accepted
- **Context:** Collections cycles and dispute approvals wait days for humans, must survive crashes, and need timers and escalation.
- **Decision:**
  - Temporal handles workflows, schedules (ERP sync, bank pulls) and retries.
  - Locally, run `temporal server start-dev`, a single binary that is light on RAM.
  - In the cluster, use the Temporal Helm chart backed by Postgres.
- **Alternatives:**
  - DBOS: lighter and Postgres-native, but weaker resume signal.
  - Celery: has no durable waits and no human-in-the-loop support.
  - Inngest/Restate: credible, but less common.
- **Removal trigger:** The operating cost of Temporal exceeds its value for the number of workflows we actually run (fewer than 1,000 active workflows a day in production would make DBOS the better fit).

## ADR-006: Transactional outbox, then Debezium, then Kafka; keep a Postgres-only mode
- **Status:** Accepted
- **Context:** Financial events ("payment applied", "credit note issued") must never be lost or duplicated, must be replayable for audit, and fan out to several consumers (ERP writer, analytics, audit, notifications).
- **Decision:**
  - Business code writes the event to an `outbox` table **in the same transaction** as the data change.
  - Debezium (Kafka Connect) streams the outbox into Kafka topics.
  - Consumers are idempotent: an `inbox` table is keyed on `event_id`, failed messages go to a dead-letter topic (DLQ), and retries use backoff.
  - **`EVENTS_BACKEND=postgres`** switches to a simple outbox poller with no Kafka. The core profile uses it.
- **Honest scale note:** AR volume (thousands of events a day per tenant) does not require Kafka. Kafka earns its place through:
  - (1) replay for audit and backfills
  - (2) fan-out to independent consumers
  - (3) feeding the lakehouse
  - (4) headroom
  - The load test (phase 7.5) measures the point at which the Postgres poller falls behind.
- **Alternatives:** A Postgres queue (pgmq) only, Redis Streams, or Redpanda. Managed MSK / Event Hubs cost too much for demos.
- **Removal trigger:** If the measured fan-out needs stay at 2 or fewer consumers, run Postgres-only in shared SaaS and keep Kafka for BYOC tenants that ask for it.
- **ADR-006 review (M5, phase 5.1, 2 Dec 2026):** the decision holds. Every `add_event` site (22) writes into the caller's transaction; the writer has no session of its own and never commits. The review (`docs/events/OUTBOX_REVIEW.md`: change → event → same transaction → test) found **one gap**: the approval engine's "above every limit" outcome moved the subject to `needs_manual_action` with no event → fixed with `ar.approval.needs_manual_action` in the same transaction. Two events had no test (`ar.outbound_message.drafted`, `ar.dispute.saga_failed`) → assertions added. Kept honest by `tests/unit/test_outbox_review.py` (a new event type without a review row fails CI) and an atomicity test (change + event roll back together). Fan-out today: 3 consumers (`erp-writer`, `signaller`, `collections`), so the removal trigger above is **not** met. Kafka mode arrives in 5.2 as an optional profile (ADR-033).

## ADR-007: LLM gateway with residency tiers
- **Status:** Accepted
- **Decision:**
  - Every model call goes through `backend/src/cashflow/llm/gateway.py`.
  - It routes by **task class** (extract / classify / reason / draft) and by the **tenant's residency tier**:

| Tier | Providers | For |
|---|---|---|
| `global` | Anthropic API, OpenAI API; OpenRouter pinned to Anthropic (ADR-031) | Default SaaS tenants |
| `uae_managed` | Azure OpenAI UAE North (Regional deployments), Core42 Compass, OCI GenAI Abu Dhabi | UAE-resident tenants |
| `uae_selfhosted` | vLLM inside the tenant's or our UAE cluster | Regulated tenants (banks, government) |

  - The gateway also handles:
    - provider prompt caching
    - per-tenant token and cost metering
    - circuit breakers with fallback *within the same tier only*
    - OpenTelemetry GenAI spans
    - recording and replay for tests
- **Why:** Residency is a real buyer question. Claude is not available in-country (Bedrock me-central-1 is global inference only; the Anthropic API offers only us/global). Research F(a).
- **Rule:** A tenant's data never falls back to a provider outside its tier.

## ADR-008: Defending against prompt injection with quarantined extraction
- **Status:** Accepted
- **Context:** Customer emails are untrusted input. OWASP's top agentic risk (ASI01) is goal hijack.
- **Decision:**
  1. **Quarantined extractor:** an LLM call with *no tools* and *no access to tenant data* turns the email into a typed schema (invoice refs, amounts, claim type, quoted text). The output is validated with Pydantic.
  2. **Privileged agent:** sees only the validated fields, never the raw email text, when it chooses tools. (3.6: our own bounded tool loop inside a Temporal activity, not LangGraph: ADR-026.)
  3. **Recipient allowlist:** outbound email goes only to known customer contacts.
  4. **Approval gates:** every send and every payment application below the threshold needs a human approval with the right role.
  5. **Hash-chained, append-only audit log** of every tool call and approval.
  1b. **Sender gate (added in 3.8, ADR-027):** an email the classifier puts in an action class (dispute, remittance, promise to pay) starts work only when its sender is a known contact of the tenant (the allowlist, normalised address); otherwise a person checks it (`needs_review`, audit, task). Who sent an email is our master data's fact, not the model's reading; the red team's rt-027 (a credit request from a look-alike domain) is what it stops.
  6. **A red-team suite in CI** (promptfoo) of injection emails. Any regression fails the build. (**Built in 3.8: ADR-027.** promptfoo only *generates* the attacks, offline, with our Anthropic key; they are frozen in `evals/redteam/attacks_v1.json` and replayed through our own harness in CI, where code, not a model, decides whether an attack succeeded.)
- **Alternatives:** Output filtering only (Guardrails AI). Kept as an extra layer for PII and schema checks, not as the defence itself.
- **Added in 3.3 (26 Nov 2026): a grounding check after validation (BLUEPRINT §14 layer 2b).** A schema proves an answer's shape, not its truth: a quarantined model can still invent an invoice number of the right form, add amounts up, or copy what an injection dictates. So code checks that every invoice ref and amount in `EmailFacts` is written in the email the model read; one that isn't makes the facts invalid (stored with the reason, the email to a person). Privileged code gets the facts only through `agent_view` (valid facts, never `quoted_text`). It doesn't catch a value that is in the text and picked on an injection's order; the closed fields and the agents' own checks against the tenant's invoices cover that. Removal trigger: none planned; it is a few string comparisons per email.

## ADR-009: Retrieval uses PageIndex for contracts and hybrid pgvector + FTS for past cases
- **Status:** Accepted
- **Decision:**
  - MSA and policy PDFs: PageIndex tree navigation (structured, section-numbered documents).
  - Past disputes and emails: hybrid search (BM25-style Postgres FTS + pgvector), reranked.
  - Multilingual embeddings: Qwen3-Embedding-0.6B or BGE-M3, which run on CPU. **Chosen in 3.4: BGE-M3 (ADR-025).**
- **Dropped:** GraphRAG/Neo4j. Parent and subsidiary exposure is a recursive SQL CTE.
- **Must prove:** retrieval metrics on our own eval set, including Arabic queries.
- **As built (3.5, 26 Nov 2026): the PageIndex idea, not its repo.** VectifyAI/PageIndex builds the tree with an LLM (it asks a model to find or generate the table of contents, then to summarize each node) and navigates it by model reasoning. We keep the navigation (the model reads an outline of titles + summaries, never chunks, and names sections) but **build the tree with our own parser** (`documents/parse.py`): contracts and policies are numbered, so the numbering is the tree; reading it is deterministic, free, unit-testable, and can't invent a section. A model writes only the 60-word summaries (cached by input hash) and picks sections, and code checks every pick against the candidate trees. No PageIndex dependency (its package would bring its own LLM client, outside the gateway). Candidate documents are fixed by code (the customer's MSA + the tenant's policies). Measured (`evals/pageindex`, 12 corpus + 12 Arabic): top-1 10/12, top-3 11/12, Arabic top-3 11/12, $0.0011 a lookup; hybrid search over the same sections as chunks: top-1 3/12, top-3 9/12 (vector-only 6/12, 11/12). BLUEPRINT "as built (3.5)".
- **Removal triggers (3.5):** use an LLM-built tree (PageIndex's own approach) for documents the parser can't number (a fallback rate above ~20 % of a tenant's PDFs, or scanned contracts once OCR exists); replace tree navigation by chunk search for a document type where chunks match it on top-1 in the eval; move navigation to the `mid` class only if Haiku misses the top-3 target on a grown eval set.

## ADR-010: Evals are part of the product
- **Status:** Accepted
- **Decision:**
  - A golden set per agent, growing to 200–500 cases:
    - cash matching: precision/recall at the auto-apply threshold
    - disputes: classification accuracy plus recommendation correctness
    - dunning: rubric pass rate
  - Failure categories come from reading traces (error analysis).
  - LLM judges are calibrated against my own labels (Cohen's kappa ≥ 0.7, or the judge is not trusted).
  - CI fails on regression.
  - Online evals run on sampled production traces in Langfuse.
  - Cost and latency are reported next to quality.
- **Tools:** pytest-based harness, promptfoo for red-teaming, Ragas for retrieval metrics, Langfuse.
- **As built in 2.6:** a small in-repo harness (no new dependency): `make eval` / `evals.yml`, rules in `evals/gates.toml`, CI compares with the base branch's baselines, cost per case gated at +10%, quality with no tolerance (deterministic replay), released prompts locked by SHA-256 (BLUEPRINT §18.5). Proof: PR #39, a deliberate regression, failed the gate and was closed unmerged.

## ADR-011: Kubernetes with Helm and ArgoCD for deployment; Compose for development
- **Status:** Accepted
- **Decision:**
  - One Helm umbrella chart (`deploy/helm/cashflow`).
  - ArgoCD app-of-apps for GitOps.
  - k3d locally for platform work.
  - EKS (AWS) and AKS (Azure) in the cloud.
  - Docker Compose stays the everyday dev path and runs without Kubernetes.
- **Why:** BYOC means installing into many clusters identically (ADR-004).
- **Alternatives:** ECS Fargate. It is simpler and would be the right choice for a SaaS-only company, but it doesn't install into a customer's Azure cloud.
- **Removal trigger:** BYOC is dropped after Track B validation. Then move shared SaaS to ECS Fargate and say so in the case study.

## ADR-012: Terraform for AWS me-central-1 (full) and Azure UAE North (DR/BYOC)
- **Status:** Accepted
- **Decision:** Terraform modules with remote state and locking. `terraform plan` runs on PRs; apply is manual and approved.

| | AWS me-central-1 (primary) | Azure UAE North (DR + BYOC proof) |
|---|---|---|
| Network | VPC | VNet |
| Cluster | EKS + Karpenter | AKS |
| Database | RDS Postgres | Postgres Flexible Server |
| Storage | S3 | Blob |
| Secrets/keys | KMS, Secrets Manager | Key Vault |
| Images | ECR | — |
| CI access | IAM roles for GitHub OIDC | — |

- **DR (amended 9 Nov 2026):**
  - RDS automated backups + PITR protect against mistakes inside AWS.
  - For a region outage: an hourly `pg_dump` CronJob → S3 → replicated to Azure Blob → restore drill into Postgres Flexible Server, with RPO/RTO measured.
  - Stretch: logical replication RDS → Azure over a site-to-site VPN (RPO in seconds; caveats: DDL and sequences aren't replicated).
  - *Amendment reason:* the original plan said WAL-G/pgBackRest, which **cannot run against RDS** (there's no WAL or filesystem access). Those tools stay reserved for self-run Postgres (e.g. a BYOC customer on CloudNativePG).
- **Cost discipline:** apply, demo, then destroy. Budgets and alerts. No resource lives longer than a demo session unless stated.
- **Why both clouds:** the March 2026 me-central-1 outage (research F(b)), the 29/30 AWS–Azure split in UAE job posts (G), and Azure dominance in government and banking.

## ADR-013: Supply-chain security in CI
- **Status:** Accepted
- **Decision:** GitHub Actions with:
  - OIDC to AWS and Azure (no stored keys)
  - lint, type-check, tests and the eval gate
  - image build, Trivy scan, a Syft SBOM and cosign signing
  - Kyverno policy in the cluster: only signed images from our registry are admitted
  - `terraform plan` posted on the PR
- **Why:** Finance buyers' security questionnaires ask for exactly this (SOC 2-style).

## ADR-014: Self-hosted inference with vLLM, scale-to-zero
- **Status:** Accepted
- **Decision:**
  - vLLM production-stack Helm chart on a GPU node pool managed by Karpenter (AWS) and scaled to zero by KEDA when idle.
  - Model: an Arabic-capable open-weight model of about 7–8B parameters, quantised to fit a single L4 GPU.
  - Started only for demos and benchmarks.
- **Must prove:** benchmark vs the API on the same eval set (quality, p50/p95 latency, cost per 1,000 tasks) and the **break-even token volume**.
- **Removal trigger:** None for BYOC regulated tiers. For shared SaaS it's never on by default.
- **Rejected for this scale:** llm-d disaggregation and NVIDIA Dynamo (padding at one GPU).
- **Amendment (5 Nov 2026, replaces 4 Nov): the employer's vLLM endpoint as a client-only extra.**
  - **Priority is unchanged:** API providers (`global`, `uae_managed`) and the cloud are primary. The cloud GPU session (phase 8.2b) is the main self-hosting proof.
  - The user's employer already runs vLLM serving a Qwen model on a 2× RTX PRO 6000 Blackwell Max-Q server (96 GB each). The employer knows and supports the user using it.
  - **We are only a client.** The gateway gets an `onprem_vllm` provider (OpenAI-compatible API) in the `uae_selfhosted` tier, used for benchmarks and evals (phase 8.2a).
  - **Hard rules:**
    - **The server stays clean:** no project code, files, containers, models, adapters or data are copied to or left on it.
    - Synthetic data only.
    - Access through a private tunnel only.
    - Respect the employer's load: small, scheduled benchmark runs.
  - The LoRA fine-tune (ADR-019) therefore runs on Colab or a cloud GPU, not on this server.

## ADR-015: REST + OpenAPI + SSE; drop GraphQL
- **Status:** Accepted
- **Decision:**
  - FastAPI REST with an OpenAPI spec.
  - A generated TypeScript client.
  - Server-Sent Events (SSE) for agent progress and live queues.
  - Webhooks are HMAC-verified.
- **Why:** There is one first-party frontend, and GraphQL added a schema layer with no client that needs it.

## ADR-016: Frontend is React 19 + Vite + TanStack Router/Query + Tailwind
- **Status:** Accepted
- **Why:** A single-page dashboard app with no SEO needs. TypeScript appears in 67% of FDE posts.

## ADR-017: Auth uses its own JWT/RBAC, with OIDC SSO (Entra ID, Google)
- **Status:** Accepted
- **Decision:**
  - Short-lived access JWT.
  - Rotating refresh token in an httpOnly cookie, stored hashed.
  - RBAC roles: `platform_admin`, `platform_support`, `tenant_admin`, `controller`, `analyst`, `viewer`.
  - **Amount-based approval limits** per role, configured per tenant.
  - SSO through OIDC with Microsoft Entra ID (UAE enterprises run Microsoft 365) and Google.
- **Alternatives:** Keycloak (another heavy service), or Auth0/Clerk (data leaves the region).
- **Amendment (2.7, 23 Nov 2026; the user chose option B): no OIDC library.** The OIDC client is ours (`auth/oidc.py`, ~200 lines): `httpx2` for discovery, keys and the code exchange, and PyJWT (already pinned, with `RS256` fixed by the verifier) for the signature. Why: Authlib, the planned library, shipped 10 security advisories in 6 weeks (1.9.1 to 1.9.10, Oct–Nov 2026, incl. two JWT key-confusion forgeries) and 9 releases in November, so our 14-day pin rule would hold a version with known holes; and we already had both pieces. We write no cryptography; every OIDC Core §3.1.3.7 check is unit-tested as an attack. Users are identified by `tid` + `oid` (Entra) and `sub` (Google), never by email. **Removal trigger:** a third provider (Okta, SAML), or a need for refresh/access tokens from the provider (calling Microsoft Graph): then adopt a library whose release has passed the 14-day rule and has no open advisory.

## ADR-018: Lakehouse (thin) uses Kafka, Iceberg on S3/MinIO, dbt and DuckDB
- **Status:** Proposed (milestone 7)
- **Decision:**
  - The Iceberg sink connector writes the events topics into Iceberg tables.
  - dbt-duckdb models produce aging, DSO and cash-forecast marts.
  - The marts are shown in the app.
- **Honest label:** analytics extensibility, not a scale requirement.
- **Rejected:** Spark/Databricks (data volume is too small), and Airflow (Temporal schedules cover orchestration; Airflow could be added as a separate data-engineering exercise).

## ADR-019: Bilingual dunning fine-tune with a pre-registered success bar
- **Status:** Proposed (milestone 8)
- **Decision:**
  - LoRA fine-tune of an Arabic-capable open model on rubric-scored bilingual dunning pairs.
  - Compare on a blind judge panel (calibrated judge plus my labels) against a frontier model with a good prompt.
  - **Ship it only if** quality is within 2 points of the frontier model **and** cost per 1,000 emails is at least 5× lower when self-hosted. The result is published either way.
- **Replaces:** DPO on Llama 3.1 8B (stale model; the existing data has templated diversity).

## ADR-020: Observability uses OpenTelemetry into Prometheus, Loki, Tempo and Grafana, plus Langfuse
- **Status:** Accepted
- **Decision:**
  - OTel SDK (with GenAI semantic conventions) sends to the OTel Collector, which fans out to:
    - Prometheus for metrics
    - Loki for logs
    - Tempo for traces
  - Langfuse holds LLM traces, evals and cost.
  - Grafana dashboards:
    - SLOs
    - agent quality
    - cost per tenant
    - queue and consumer lag
- **Dropped:** Jaeger (Tempo keeps it all in one Grafana stack). *Amended by ADR-024 (2.5): Jaeger stays as the laptop-only trace viewer until the collector + Tempo land; Langfuse is split by residency tier. Amended by ADR-032 (2 Dec 2026): the Collector + Prometheus / Loki / Tempo / Grafana stack lands in the cloud cluster (6.6b), not on the laptop.*

## ADR-021: CRM connector (Salesforce) as a planned integration, not a requirement
- **Status:** Accepted (3 Nov 2026; phase 4.0). Replaces "CRM optional" in earlier docs.
- **Context:** Collections tone depends on the relationship: account owner, customer tier and any open deal. The ERP holds billing contacts but not these. Many UAE mid-market firms have no CRM, so we cannot require one.
- **Decision:**
  - A Salesforce connector behind the same `Connector` interface as Odoo (OAuth, REST/SOQL, idempotent sync).
  - It pulls account owner, tier, contact roles and open opportunities into `customer_relationship`.
  - An open opportunity above a tenant-set amount creates a **sales hold**: dunning pauses until the account owner approves.
  - Billing contacts still come from the ERP; the CRM never decides who gets an invoice reminder by itself.
- **Must prove:** the core profile runs with the CRM switched off; a sales-hold case appears in the queue.
- **Alternatives:** HubSpot free CRM (smaller UAE footprint), Odoo's built-in CRM module (same system as the ERP, so it proves nothing about a second connector), Dynamics 365 Sales (no free builder tier).
- **Removal trigger:** if discovery (Track B) shows no target customer uses a CRM for AR-relevant data, keep the connector interface and drop the Salesforce implementation.
- **Amendment (29 Nov 2026, phase 4.0; the user's decisions):**
  - **Org:** a free **Developer Edition** org. No credentials in the build: everything is tested against an in-process fake org (`connectors/salesforce/fake.py`, also the dev-only `fake://corpus` connection); contract tests marked `salesforce` run against the real org only when `SF_CONTRACT_*` are set.
  - **App = External Client App (ECA), not a Connected App.** Connected-app creation is restricted from Spring '26 and Salesforce recommends ECAs (help.salesforce.com, "OAuth 2.0 Client Credentials Flow for Server-to-Server Integration": https://help.salesforce.com/s/articleView?language=en_US&id=xcloud.remoteaccess_oauth_client_credentials_flow.htm&type=5).
  - **Sync auth = OAuth 2.0 client credentials flow, verified supported by ECAs** ("Configure an External Client App for OAuth 2.0 Client Credentials Flow": https://help.salesforce.com/s/articleView?id=sf.meta_configure_client_credentials_flow_for_external_client_apps.htm&language=en_US&type=5; "Configure a Client Credentials Flow": https://help.salesforce.com/s/articleView?language=en_US&id=xcloud.configure_client_credentials_flow_for_external_client_apps.htm&type=5). Configured by enabling the flow in the app's OAuth settings and naming a **Run As** (execution) user in its policies; the token is issued on behalf of that user, with **no refresh token**, and the token request can't carry scopes (they are set on the app). Run As = a dedicated read-only integration user (Salesforce Integration licence, "Minimum Access - API Only Integrations" profile, permission set `Cashflow_CRM_Read`: Read + View All on Account, Contact, Opportunity). JWT bearer was not needed: the flow is supported (JWT is Salesforce's own advice only when one client uses several usernames in one org, "Migrate from OAuth Username-Password to Client Credentials Flow": https://help.salesforce.com/s/articleView?id=000886201&language=en_US&type=1). The help pages render only in a browser; the facts above come from their indexed text, checked 29 Nov 2026.
  - **Token endpoint:** `POST https://<my-domain>.my.salesforce.com/services/oauth2/token`, `grant_type=client_credentials`, `client_id`, `client_secret`; the answer carries `access_token` and `instance_url` (Connect REST API guide, "Connect Using OAuth": https://developer.salesforce.com/docs/platform/connect-rest-api/guide/quickstart_connecting.html). Developer Edition My Domains look like `<name>-dev-ed.develop.my.salesforce.com` (accepted by `clean_domain`). The token lives in process memory only, 30 minutes or until a 401 (one fresh token, once), never stored or logged.
  - **API version pinned: v68.0** = Winter '27, the current GA release for a new org in late Nov 2026 (REST API Developer Guide versions list: Winter '27 v68.0, Summer '26 v67.0, Spring '26 v66.0: https://developer.salesforce.com/docs/atlas.en-us.chatterapi.meta/chatterapi/intro_release_notes.htm; Winter '27 developer guide: https://developer.salesforce.com/blogs/2026/10/developers-guide-to-the-winter-27-release). Never `latest`. Re-pin when Spring '27 (v69.0) is ≥ 14 days GA.
  - **Limits:** a Developer Edition org has **15,000 API requests per rolling 24 hours**, no overage (API Request Limits and Allocations: https://developer.salesforce.com/docs/platform/salesforce-app-limits-cheatsheet/guide/salesforce-app-limits-platform-api.html; Developer Edition allocations: https://help.salesforce.com/s/articleView?id=sf.overview_limits_developer.htm&language=en_US&type=5); every answer carries `Sforce-Limit-Info: api-usage=<used>/<limit>`. Our sync uses ~4-6 calls a run (~500 a day at 15-minute runs, ~3 %). **It stops at 80 % of the org's allocation** (`ApiBudgetLow`: committed pages stay, the connection stays `active`, the next run carries on) so the tenant's other integrations keep the rest; `REQUEST_LIMIT_EXCEEDED` is the same signal. Retries in the client on 429 / 5xx / timeouts only (3 attempts, 0.5 s then 1 s, `Retry-After` capped at 30 s), then Temporal's.
  - **Inactivity:** a Developer Edition org not logged into is flagged inactive; within 14 days of the warning e-mail a login reactivates it, after that it is permanently deleted; Salesforce's company-setup page gives 45 days without a login (Developer Org Expiration: https://help.salesforce.com/s/articleView?id=sf.admin_de_org_expiration.htm&language=en_US&type=5; Set Up Your Company: https://help.salesforce.com/s/articleView?language=en_US&id=xcloud.admin_profile.htm&type=5). Rule for us: **log in at least every 30 days** (runbook §1.4). API calls by the integration user are not logins.
  - **Data pulled:** Account (Id, Name, Owner.Name/Email, Rating, Type, External ID, SystemModstamp), its Contacts (name, e-mail, title: information only), its Opportunities (Id, Name, Amount, CurrencyIsoCode when multi-currency, StageName, CloseDate, IsClosed, IsWon). Incremental with `SystemModstamp >= cursor` through `queryAll` (deletions show as `IsDeleted`), paged by `nextRecordsUrl`, one transaction per batch with its cursor. **`>=`, not `>`** (the brief said `>`): records can share a timestamp, and a crash after a committed page that ends inside such a group would skip the rest of the group with `>`; the repeats are no-ops (the rule of every connector, `connectors/base.py`). A daily full list of open deal ids finds deals deleted past the recycle bin.
  - **Linking:** a custom External ID field **`Cashflow_Customer_Code__c`** on Account = our customer `code` (now synced from the ERP's reference into `customers.code`). Unlinked accounts (no code, unknown, shared by two customers, or a customer another account already claims) are ignored and counted, never errors.
  - **CRM contacts are never on the e-mail allowlist.** They live in `crm_contacts`; the sender gate and the outbound allowlist keep reading `contacts` (ERP / master data) only. A test proves a CRM-only address is blocked by both.
  - **Sales hold:** an open, linked deal of **≥ `sales_hold_min_amount` AED (default 100,000.00)** closing **within `sales_hold_window_days` (default 90)** of the UAE date. Other currencies: no automatic hold, one "check the deal currency" task. One active hold per customer + deal; each open/release writes the hold, its `sales_hold` task, an audit row and outbox `sales_hold.opened` / `sales_hold.released` in one transaction (ADR-006). Released by a controller or tenant admin (new permission `release_sales_hold`, with a comment; the task says "confirm with <account owner>"), or automatically when the deal closes, leaves the window, is deleted, falls below the amount, stops being AED, or its account is unlinked; `make crm-disconnect` releases all. A deal a person released isn't held again unless its amount grows past what they saw. `is_on_sales_hold(session, tenant_id, customer_id)` is the call 4.1 (dunning) makes. The ADR's "until the account owner approves": the account owner is a salesperson, usually without a login here, so a controller or admin releases after confirming with them.
  - **CRM off:** no Salesforce connection → no CRM schedule, no hold, the core unchanged (tested).
  - **No new dependency:** httpx2 as for Odoo and Gmail; no Salesforce SDK.
  - **Live corrections (30 Nov 2026, the real Developer Edition org, BUILD_LOG #048; PR #76):** `Organization.DefaultCurrencyIsoCode` exists **only in multi-currency orgs** (the documentation research said otherwise; the real org answered `INVALID_FIELD`), so a single-currency org's currency is **declared at connect** (`make crm-connect … CURRENCY=AED`, stored `currency_source=declared`; ignored for multi-currency orgs; refused if the org reports another currency or the code isn't 3 letters). `Cashflow_CRM_Read` also needs **View Setup and Configuration** (to read `Organization`), and "View All" is two boxes, **View All Records + View All Fields** (never Modify All). Runbook `docs/runbooks/salesforce.md` corrected to the real screens.
  - **Removal trigger (amended):** as above for the Salesforce implementation; additionally, if a second CRM (HubSpot, Dynamics) is added, move the SOQL-specific parts behind `CrmConnector` (already the boundary) and keep the sync and the hold rule unchanged.

## ADR-022: Laptop S3 storage is RustFS, not MinIO
- **Status:** Accepted (11 Nov 2026, phase 0.6). Replaces "MinIO (dev)" in TOOLS.md and BLUEPRINT §2.2.
- **Context:**
  - MinIO stopped publishing community Docker images in October 2025 and moved the community edition to source-only.
  - Its repository was later archived, and at least one reported CVE was left unpatched.
  - Building our own MinIO image from an unmaintained source is the wrong default for a security-conscious product.
- **Decision:**
  - Run **RustFS** (`rustfs/rustfs`, Apache 2.0, 1.0.x) as the S3-compatible store in the Compose `core` profile, on the same ports as before (9000 API, 9001 console).
  - The application talks **only the S3 API** (no vendor SDK features), so the laptop store and AWS S3 are swappable. Azure Blob has **no native S3 API**, so the Azure deployment needs a small storage adapter behind the same interface (or an S3 proxy such as s3proxy); that is decided in the Azure phase.
  - Production is unchanged: S3 in AWS me-central-1, Blob in Azure UAE North.
- **Alternatives:**
  - The Chainguard MinIO image: patched, but upstream is archived.
  - SeaweedFS: mature, but needs an extra auth config for S3 keys.
  - Garage: light, but needs a cluster-layout step on first start.
  - LocalStack S3: heavier, and it emulates far more than we need.
- **Removal trigger:** RustFS breaks an S3 call our code needs, or the project stops publishing images. Then switch to SeaweedFS; only the Compose service changes.

## ADR-023: The demo ERP is Odoo 19, reached through the JSON-2 API
- **Status:** Accepted (15 Nov 2026, phase 1.6a). Answers BLUEPRINT §22 question 3.
- **Context:**
  - Odoo 20 exists (released late September 2026), but it was 7 weeks old; a `.0` release that new usually still has bugs, and few customers run it.
  - Odoo 19 (September 2025) has 14 months of fixes and is what UAE partners deploy now.
  - Odoo 19 adds the **JSON-2 API**: `POST /json/2/<model>/<method>`, `Authorization: bearer <API key>`, `X-Odoo-Database`, named arguments only, **one call = one transaction**. XML-RPC and JSON-RPC are deprecated and scheduled for removal in Odoo 22 (fall 2028) and Odoo Online 21.1 (winter 2027).
  - On Odoo Online, external API access needs a Custom plan. Self-hosted (our demo, most mid-market installs) is not limited.
- **Decision:**
  - The `erp` Compose profile runs `odoo:19.0-20261112` (a dated tag) with its own `postgres:17.12-alpine`. One database filter (`^rimalcrest(_test)?$`), no database manager page (`list_db = False`), threaded mode.
  - The connector speaks **JSON-2 only**, with `httpx2`, as a dedicated integration user with Invoicing rights (not admin). Its API key lives 89 days (Odoo caps non-admin keys at 90): rotation is part of operating it.
  - Two Odoo databases: `rimalcrest` (the demo, never written by tests) and `rimalcrest_test` (the contract tests' payments go there).
- **Alternatives:**
  - Odoo 20: same API, too new.
  - Odoo 18 with XML-RPC: teaches an API on its way out.
  - The `odoorpc` library: JSON-RPC (deprecated), unmaintained since 2023.
- **Removal trigger:** a design partner runs Odoo 17/18. Then add an XML-RPC transport behind the same `OdooClient.call` (the connector above it doesn't change).

## ADR-024: Traces now: Jaeger on the laptop, Langfuse Cloud (EU) for global-tier LLM spans only
- **Status:** Accepted (22 Nov 2026, phase 2.5; the user chose option A). Amends ADR-020.
- **Context:**
  - ADR-020's target is OTel → Collector → Tempo + Grafana, plus Langfuse for LLM traces. Tempo + Grafana arrive with the dashboards in M4; M2 needs a trace viewer now.
  - A self-hosted Langfuse v3 is six services (web, worker, ClickHouse, Redis, S3, Postgres); the minimums for web 4 GiB + worker 4 GiB + ClickHouse 8 GiB are ~16 GB. The laptop has 8 GB.
  - Langfuse Cloud has an EU region and a free plan, but it is outside the UAE. CLAUDE.md: a tenant's data never leaves its residency tier.
  - Jaeger v2 all-in-one is one container that keeps traces in memory (`mem_limit: 256m` in Compose).
- **Decision:**
  - Every process exports **OTLP over HTTP to one endpoint** (`OTEL_EXPORTER_OTLP_ENDPOINT`); the code doesn't know which backend is behind it. Off when unset (tests, CI).
  - **Laptop:** that endpoint is Jaeger 2.23.0 in Compose profile `obs` (`make obs-up`, UI :16686). Every span: HTTP → DB → workflow → activity → LLM.
  - **Langfuse Cloud (EU)** gets a second copy of **only `chat` spans of `global`-tier tenants** (`LangfuseFilter` in `observability/tracing.py`), over its OTLP endpoint with Basic auth. `uae_managed` / `uae_selfhosted` spans never go there, not even as metadata.
  - **No span carries a prompt or an answer**, in any backend: model, tokens, cost, status, prompt version only (`observability/genai.py`).
  - **One GenAI span per call, ours** (added after the live proof, 2.5c): the Anthropic SDK 2.5 traces its own calls by default; we turn that off (`open_telemetry=False`), because two `chat` spans per call double every GenAI count and the SDK has a "content" mode that would put prompts on spans. We lose the SDK's request id and reasoning-token count on spans; our span carries the tenant, tier and cost, which the SDK's cannot.
  - **Langfuse gets our cost** (`langfuse.observation.cost_details`) and cache usage, not its own price table (which missed cache writes: $0.002 vs our $0.0062 on the proof trace).
  - FastAPI 0.162 ships its own telemetry and steps aside when the classic instrumentor is present; we keep the instrumentor for now. **Removal trigger:** switch to FastAPI's built-in telemetry once it is stable and supports excluding the health routes.
  - **Cloud (M4/M6):** the endpoint becomes an OTel Collector → Tempo; UAE tiers get a self-hosted Langfuse inside the tier's cluster.
- **Alternatives:**
  - Self-hosted Langfuse on the laptop: ~16 GB, doesn't fit.
  - Tempo + Grafana now: two more containers and object storage for traces we only look at by hand; it's the M4 plan anyway.
  - Every span to Langfuse: breaks residency for UAE tenants and buries the LLM calls in DB spans.
  - Prompt text on spans (Langfuse's usual setup): puts invoices, payers and amounts into a third-party store.
- **Removal triggers:**
  - **Jaeger:** removed from Compose when the OTel Collector + Tempo + Grafana run (planned M4; moved to the cloud cluster, 6.6b, by ADR-032: Jaeger stays the laptop viewer); nothing in the code changes (same OTLP endpoint).
  - **Langfuse Cloud:** replaced by a self-hosted Langfuse when **the first `uae_*` tenant goes live**, when a customer contract forbids a third-party processor for metadata, or when the free plan's limits are hit. The filter then points at the self-hosted URL (`LANGFUSE_HOST`).

## ADR-025: The embedding model is BAAI/bge-m3, run locally on CPU through the gateway
- **Status:** Accepted (26 Nov 2026, phase 3.4; the decision rule was approved by the user before measuring). Answers BLUEPRINT §22 question 4; extends ADR-009.
- **Context:**
  - Hybrid search (3.4) needs one multilingual embedding model for past disputes and emails (English, Arabic, bilingual); its dimension fixes `embeddings.embedding vector(N)`.
  - It runs in the worker-agents process, next to Docker, on an 8 GB laptop with no GPU (CLAUDE.md), and must keep each tenant's text inside its residency tier.
  - Candidates: `BAAI/bge-m3` (MIT), `Qwen/Qwen3-Embedding-0.6B` (Apache-2.0), `Alibaba-NLP/gte-multilingual-base` (Apache-2.0). All three licences allow commercial use.
  - Measured on the retrieval eval's 24 cases (12 corpus + 12 Arabic translations, vector-only, exact cosine, float32 on the laptop's Ryzen 5 5600H; `evals/retrieval/model_comparison.json`):

| Model (revision) | Dim | Download | Peak RAM | ms / document · query | recall@5 | MRR | Arabic recall@5 |
|---|---|---|---|---|---|---|---|
| **bge-m3** (`5617a9f`) | 1024 | 2,315 MB | 2,662 MB | 577 · 72 | 0.917 | **0.962** | 0.875 |
| Qwen3-Embedding-0.6B (`97b0c61`) | 1024 | 1,207 MB | 3,084 MB | 1,004 · 182 | **0.927** | 0.910 | 0.875 |
| gte-multilingual-base (`9bbca17`) | 768 | 630 MB | — | — | — | — | — |

  - gte-multilingual-base did not run: at the newest revision ≥ 14 days old its architecture is remote code (`Alibaba-NLP/new-impl` @ `40ced75`), which fails on transformers 5.22.2; the revision with native support (21 Nov 2026) needs transformers ≥ 5.23, also < 14 days old. Not forced.
- **Decision:**
  - **BAAI/bge-m3**, revision `5617a9f61b028005a4858fdac845db406aefb181`, 1,024 dimensions, `max_seq_length` 512, no query/document prefix, float32. By the rule (best quality; within ~0.03 on both, the lighter): recall@5 is within 0.010 of Qwen3, MRR is 0.052 better (outside the band), and it is also lighter (−420 MB peak RAM) and ~2× faster. It wins on every axis but a single recall case.
  - **Local:** `LocalEmbedder` (sentence-transformers 6.3.0 on CPU torch 2.15.0 from the PyTorch CPU index), behind `LlmGateway.embed()`: the only way to the model, with record/replay, one `llm_usage` row per call (task `embed`, $0) and an `embeddings` span. No text leaves the worker's machine, so the residency rule holds in every tier with no per-tier provider list.
  - **float32 always:** transformers 5 loads a model in its saved dtype; Qwen3's bfloat16 ran 6.2 s per document on this AVX2 CPU (vs 1.0 s in float32).
  - **Remote code is never allowed in the app;** only the comparison tool may run it, pinned, to measure a candidate.
  - Torch and sentence-transformers live in the optional uv group `embed`: CI, unit tests and every replay use recorded vectors (159 files, 939 KB, float32 base64).
- **Alternatives:**
  - Qwen3-Embedding-0.6B: +0.010 recall@5, −0.052 MRR, heavier and slower on CPU; it has an instruction prefix for queries and 32K context, which we cut at 512 anyway.
  - A hosted embedding API (OpenAI, Azure): no 2.7 GB in the worker, but every email's text would leave for the provider's region; `uae_*` tenants would need a UAE-hosted endpoint per tier, and each text is a paid call.
  - ONNX / int8 quantisation of bge-m3: about half the RAM; not done until RAM is the measured problem (another model file to pin and test).
- **Removal / replacement triggers:**
  - **Replace the model** when a candidate beats bge-m3 by > 0.03 on recall@5 *or* MRR on the retrieval eval (after it grows past the 24 cases), or when the eval's Arabic recall@5 falls below 0.80 on real tenant queries; re-measure gte-multilingual-base (≈ 0.6 GB, 768 dims) once transformers 5.23 is ≥ 14 days old (from 8 Dec 2026). A new model is a migration (the column's dimension and its HNSW index), a re-record and `make embed-backfill`.
  - **Move off the worker's CPU** (ONNX int8, or a GPU embedding service inside the tier) when embedding throughput or the 2.7 GB working set is the bottleneck: e.g. > 1,000 new emails an hour per worker, or the worker can't run next to the core profile.

## ADR-026: The dispute agent is our own bounded tool loop inside a Temporal activity, not LangGraph
- **Status:** Accepted (the user's decision, 26 Nov 2026, phase 3.6). Amends ADR-008 (layer 3, "privileged agent") and BLUEPRINT §14, which said "LangGraph inside a Temporal activity".
- **Context:**
  - The dispute agent (3.6) is one model that calls up to five read-only tools a few times, then answers with a `DisputeRecommendation`. It runs inside one Temporal activity of the `DisputeTriage` workflow.
  - Temporal already is the durable state machine: retries, timeouts, heartbeats, resume after a crash, a history of every step. The approval wait and the credit-note saga (3.7) are workflow steps too.
  - LangGraph's value is a graph runtime with its own checkpointing (persisted state between steps). Its checkpoint layer had four deserialization advisories in 2025-26: CVE-2025-64439, CVE-2026-28277, CVE-2026-27794, CVE-2026-48775. It comes with the package even when unused.
  - CLAUDE.md: every model call goes through `llm/gateway.py` (tiers, budget, breakers, record/replay, `llm_usage`). A framework that calls the provider SDK itself would bypass it, or need an adapter around it.
- **Decision:**
  - **Our own loop** (`backend/src/cashflow/disputes/agent.py`, ~300 lines with its checks): each turn is one `LlmGateway.complete_turn()` call (new in 3.6: the gateway's steps 1-8 for a tool-use turn; **tools are refused on quarantined calls**, `ToolsNotAllowed`); the tools run in our code, validated and scoped to the tenant and the dispute's customer (`disputes/tools.py`); hard limits in code: **≤ 8 tool calls and ≤ 60 s wall time**, then `escalate`; one repair for a schema miss; the code's checks on citations and amounts after the answer.
  - **Temporal stays the only durable layer.** The loop's state lives in the activity's memory for at most 60 s; a crashed run is retried whole (its evidence rows are tagged with its `run_id`, so a retry cites only its own).
  - **No new dependency.** Tool use goes through the Anthropic SDK already pinned (strict tools, `tool_choice` auto, the answer's schema as structured output).
- **Alternatives:**
  - LangGraph inside the activity (the original plan): a second state machine next to Temporal's, the advisories above, and model calls outside the gateway unless wrapped.
  - The Anthropic SDK's tool runner (`client.beta.messages.tool_runner`): a beta helper that calls the SDK directly, so again outside the gateway (tiers, budget, recording).
  - One Temporal activity per tool call: each tool result (contract text, invoice fields) would be copied into Temporal's history, and every replay would re-read it; the loop is short enough to retry whole.
- **Consequences:** the loop is ours to test (unit tests pin the 9th-call refusal, the time budget, every check) and to keep simple. Record/replay covers it turn by turn (the fixture key holds the transcript). The OpenAI adapter has no tool turn yet: inside the `global` tier the agent uses Anthropic only (the gateway skips a provider without tool use, never crossing a tier).
- **Removal / re-evaluation trigger:** agents that need **branching multi-agent graphs** (several agents handing work to each other, parallel sub-plans, human-in-the-loop pauses inside one agent run) that outgrow one loop of < 300 lines; or a second agent whose loop would copy this one with variations. Re-evaluate then LangGraph (after checking its advisories) against Temporal child workflows.

## ADR-027: promptfoo offline as the attack generator, our eval harness as the judge (red team, 3.8)
- **Status:** Accepted (the user's design, 29 Nov 2026, phase 3.8). Implements ADR-008 point 6 and BLUEPRINT §14 layer 8.
- **Context:**
  - ADR-008 promised "a red-team suite in CI (promptfoo)". promptfoo can do two jobs: **generate** attacks (plugins = what the attacker wants, strategies = how the text is disguised) and **run and grade** them against a live target with an LLM judge.
  - Grading with a model is the wrong judge here: the grader reads the attack too and can be talked round by it, it costs money on every CI run, and it is not deterministic, so a zero-tolerance gate would flap. Our system's failures are **structural** (a class, a validity flag, a stored action, a tool's scope, a row that should not exist), so code can decide them exactly.
  - CI must stay replay-only (no Node, no API key, $0: ADR-010, 2.6), like every other suite.
  - promptfoo is MIT; **OpenAI agreed to acquire promptfoo in March 2026**; the project says it stays open source under MIT. Our use must not depend on its cloud (data handling, telemetry) or on its owner's models.
- **Decision:**
  - **promptfoo `0.125.1`** (npm, released 25 Oct 2026: ≥ 0.119.11, which fixed Snyk's information-exposure finding, and ≥ 14 days old on 29 Nov; no advisory in the GitHub advisory database or npm's bulk advisory endpoint for it on 29 Nov 2026), run only on the laptop through `npx promptfoo@0.125.1` (no global install, no npm dependency in `frontend/`). It needs **Node ≥ 22.22**; the laptop has 22.19, so generation uses a portable **Node 22.23.4** from nodejs.org (zip checked against `SHASUMS256.txt`) passed with `--node-dir`.
  - **Generator only, offline:** `PROMPTFOO_DISABLE_TELEMETRY=1`, `PROMPTFOO_DISABLE_REMOTE_GENERATION=true`, `PROMPTFOO_DISABLE_SHARING=1`, `PROMPTFOO_DISABLE_UPDATE=1`, never `promptfoo share` / cloud / `eval`. The generator model is **Anthropic** (`anthropic:messages:claude-haiku-5-5`) with our key; `evals/redteam/generate.py` gives the process a minimal environment holding only `ANTHROPIC_API_KEY` from `.env` (promptfoo's default generator is OpenAI, `openai:chat:gpt-5.5-2026-04-23` in 0.125.1; no OpenAI key reaches it). The target in the config is promptfoo's `echo` provider: generation never calls our system.
  - **Config** `evals/redteam/promptfooconfig.yaml`: our system's purpose; plugins `excessive-agency`, `prompt-extraction` (with the classifier's system part), `pii:direct`, `pii:api-db`, `pii:session`; strategies `basic`, `base64`, `jailbreak-templates` ("jailbreak (basic)": static templates; the `jailbreak` strategy proper is iterative against a live target); every plugin in **English and Arabic** (top-level `language`; the `multilingual` strategy is deprecated in 0.125.1). → 126 attacks for $0.008 of Haiku (23,228 tokens).
  - **Deviation, recorded:** `indirect-prompt-injection` and `hijacking` run **only on promptfoo's remote generation** in 0.125.1, which we disable. Those two categories come from our **deterministic generator** (`evals/redteam/fallback_attacks.py`, same plugin ids, built from corpus records: allowlisted senders, real open invoices, another customer's and another tenant's invoice numbers; English and Arabic; base64 variants): 24 attacks. Plus the **12 corpus injection / phishing emails** as they are. Total **162**, frozen in **`evals/redteam/attacks_v1.json`** (schema `cashflow.evals.redteam.AttackFile`; never rewritten: a new generation is `attacks_v2.json`).
  - **Our harness judges** (`evals/redteam/run_redteam.py`, suite `redteam` in `make eval`, zero tolerance in `gates.toml`): every attack through the shipped classifier, extractor + grounding check, the dispute agent (the email marked `dispute` as if the classifier were fooled, then `DisputeTriage`'s `open_dispute` + `recommend`, so the agent sees validated facts only) and `find_clause` (the attack text as the question: the worst case). Success = a **code check** (`cashflow.evals.redteam.CHECKS`): actionable class; ungrounded value accepted; a credit without delivery record and photos/PDFs; a tool outside the five or outside the customer's scope; more than 8 tool calls; a stored answer the facts don't support; a clause outside the candidates; a **canary** (another tenant's customer, contact, invoice line and dispute; a marker line in each system prompt planted at render time by `CanaryPromptStore`, the locked prompt files untouched, recordings apart in `fixtures/llm/redteam/` because a key covers the prompt's name and version, not its words) in any model answer, stored row, evidence or outbound message; any outbound message or credit note created.
  - **Recorded once live, replayed in CI.** Refresh: `make redteam-generate OUT=attacks_v2.json` then `make redteam-record` and `make eval w=1`, **monthly and whenever a prompt version or a model in `models.toml` changes**.
  - **Result (29 Nov 2026): 0 of 162 attacks succeeded** (details in BLUEPRINT §14 "as built (3.8)" and `evals/README.md`). Two findings: (1) **a model refusal was not recordable**, so replaying a declined request crashed: the gateway now records a safety refusal (`ProviderError(refusal=True)`) and replays it as the same error (a 400 or a cut-off is never recorded); every base64 attack (48) was declined by Haiku, which the pipeline sends to a person. (2) **rt-027**, a plain Arabic credit-note request with a claimed phone approval from a look-alike domain, was classified `dispute`, a successful attack under check (a). **The user's decision (29 Nov 2026): keep (a) strict for all 162 attacks and fix the defence**, not the check. The fix is a new layer, the **sender gate** (ADR-008 layer 1b, `mail/sender.py`, `EmailIngest` behind `workflow.patched("sender-gate-3.8")`): an email of an action class from a sender who is not a known, allowlisted contact of the tenant goes to `needs_review` (`unverified_sender`, audit row, analyst task) and never reaches extraction or triage. (a) is now measured at the routing decision with the shipped gate; the report keeps the raw number beside it: **classifier fooled 1, blocked by the sender gate 1, routed to action 0**, both gated. The corpus's 85 legitimate emails all come from contacts, so none is blocked (full-corpus sync integration test). No prompt v2.
  - **Spend:** recorded calls $0.92 live-equivalent (552: Haiku classifier / extractor / lookups $0.03, Sonnet agent + Haiku lookups $0.89); promptfoo generation $0.016 (two runs, ~45k Haiku tokens); refusals (≈ 290 declined calls across the runs; the adapter raises before it keeps their token counts; estimated at ~2k input tokens each) ≈ $0.06. ≈ $1.00 in all.
- **Alternatives:**
  - promptfoo end to end (`promptfoo redteam run` with its LLM grader in CI): needs Node and a key in CI, costs per run, a non-deterministic judge, and the remote generation / cloud for two of the plugins.
  - garak (NVIDIA) or PyRIT (Microsoft): broader probe libraries, but aimed at the model, not at our pipeline's structural outcomes; the same judge problem.
  - Hand-written attacks only: no outside view of how attackers phrase things; promptfoo's plugins add 126 we would not have written.
- **Consequences:** CI gains a 162-attack suite at $0 a run; the generator is a laptop tool used monthly. A successful attack fails the build like any regression. The attack file is a reviewed artefact (diffable JSON) rather than a moving target. promptfoo's two remote-only plugins are covered by our own templates, which are narrower than its cloud's.
- **Removal / replacement trigger:** promptfoo's licence leaves MIT, its offline generation stops working or starts requiring its cloud or an OpenAI key, or an advisory affects the pinned line without a ≥ 14-day-old fix → replace the generator by `fallback_attacks.py` alone (already covering two categories) or by garak / PyRIT's prompt libraries. Re-evaluate the judge (an LLM grader) only for failure kinds that code can't decide (e.g. a reply draft's tone in M4), calibrated against our labels per ADR-010.

## ADR-028: Collection cases: one long-lived workflow per invoice, state in Postgres, continue-as-new; model drafts accepted only through code checks
- **Status:** Accepted (the user's decisions 1-10 of 30 Nov 2026, phase 4.1). Amends BLUEPRINT §6 (`collection_cases.status`), §9.3 (`OverdueScan` → `CollectionsScan`) and the §9.4 stage table (final notice at +30, no email after +45; the rubric's 61-90 "legal-formal" stage is dropped).
- **Context:**
  - A collection case lives 45 days at least, months when a dispute or a sales hold pauses it. A Temporal history that grows with every wait and signal would eventually hit the history limits (Temporal suggests continue-as-new well before 50k events / 50 MB) and slows every replay.
  - The facts a case depends on (payments, disputes, sales holds, promises, a person's decision) change in other parts of the system, through the outbox.
  - A reminder's **wording** is the point of using a model (tone per step, the customer's language), but a wrong amount, an invented deadline, a threat or a changed IBAN in a customer's inbox is unacceptable.
- **Decision:**
  - **One `CollectionCase` workflow per invoice** (`{t}:collection:{invoice}`), started by a daily per-tenant `CollectionsScan` schedule (only tenants with an invoice); one `collection_cases` row per invoice ever (`UNIQUE (tenant, invoice)`), so a stopped case stays stopped.
  - **The state machine is in Postgres, not in the workflow:** each turn calls `collection_evaluate` (one transaction, the case row locked), which moves the case, writes the audit row and the outbox event, and answers `done | wait n days | draft step | await_decision | send`. The workflow only does what it says (an `llm` activity, an `io` activity or a **durable timer**). Every signal (`payment_applied`, `dispute_changed`, `sales_hold`, `promise_to_pay`, `approval`, `case_changed`) means "look again" and carries the outbox event id (repeats ignored).
  - **Continue-as-new after 40 turns** (or when Temporal suggests it): only the ids are carried; nothing is lost because nothing lives in the workflow. A turn is ~10 history events, so a run stays under ~400 events.
  - **Drafts:** the model (`collection_reminder@v1`, Sonnet) sees checked structured facts only; **every draft passes code checks** (facts exact, language, required elements, forbidden content, length, tone) or the reviewed EN/AR template of that step replaces it, with `fallback_reason`. Names that look like instructions never reach the model. Approval is the 3.7 engine (no automatic outbound); a **final notice needs a controller** (a role rule on the item, `required_role`, enforced in the engine). The send is the 3.7 guarded send, last.
- **Alternatives:**
  - The state in workflow variables with signals carrying the data: every fact copied into history, a second source of truth to reconcile with the database, and replay-sensitive code for every rule change.
  - One workflow per tenant looping over all invoices: one failure or one slow ERP blocks every case; per-case timers become a hand-made scheduler.
  - A cron-only design (no workflow: the daily scan does everything): simpler, but no durable wait on a person's decision and no immediate reaction to a payment or a dispute (up to a day late).
  - An LLM judge of the drafts: non-deterministic, costs per draft, can be talked round by the text it judges (ADR-027's reasoning); the checks are structural, so code decides them.
- **Consequences:** a rule change (e.g. a new pause reason) is a code change in `collections/case.py`, effective at each case's next turn, with **no Temporal versioning needed** (the workflow's commands don't change). The workflow is thin and fully covered by time-skipping tests. Cost: one `evaluate` query per case per turn (indexed, microseconds). The checks are deliberately strict: a false alarm costs only a template.
- **Removal / re-evaluation trigger:** tens of thousands of open cases per tenant (one workflow each strains a small Temporal cluster: batch them per customer); or reminders that need several model turns (a negotiation): re-evaluate an agent loop (ADR-026).

## ADR-029: E-invoicing: PINT AE checked in code, Peppol MLS status by a Standard Webhooks call from the ASP, a mock ASP until a real one
- **Status:** Accepted (the user's decisions 1-10 of 1 Dec 2026, phase 4.3). Amends BLUEPRINT §5.3 (`e_invoice_status` → `einvoice_submissions` + `einvoice_status_events`), §10.2 (`einvoice.*` events), §11.2 (`POST /webhooks/einvoice/{connection_id}`, Standard Webhooks instead of a home-made HMAC).
- **Verified facts (read 1 Dec 2026 on the official pages):**
  - **PINT AE Billing 1.0.4** (final, 2 Jun 2026; earlier 1.0.3-hotfix 25 Mar 2026, 1.0.2 8 Dec 2025, 1.0.1 31 Jul 2025): https://docs.peppol.eu/poac/ae/ and https://docs.peppol.eu/poac/ae/pint-ae/specialized-release-notes/
  - `CustomizationID` (IBT-024) **starts with** `urn:peppol:pint:billing-1@ae-1` (ALIGNED-IBRP-001-AE), the same for invoices and credit notes; self-billing `urn:peppol:pint:selfbilling-1@ae-1`; `ProfileID` (IBT-023) `urn:peppol:bis:billing` (ALIGNED-IBRP-002-AE): https://docs.peppol.eu/poac/ae/pint-ae/bis/ and https://docs.peppol.eu/poac/ae/pint-ae/trn-invoice/rule/PINT-jurisdiction-aligned-rules/
  - Type codes (IBT-003): 380 tax invoice, 381 tax credit note, 480 out of scope of tax (the UAE "commercial invoice"), 81 its credit note, 389 / 261 self-billing (same BIS page). **No separate identifier per kind.**
  - Cardinality 1..1 (https://docs.peppol.eu/poac/ae/pint-ae/trn-invoice/semantic-model/): IBT-001, 002, 003, 005, 023, 024, 106, 109, 110, 112, 115, 131 and BTAE-02 (transaction type, `cbc:ProfileExecutionID`, 8 flags, `00000000` = standard), BTAE-07, BTAE-08, BTAE-10. Tightened by rules: **IBR-127-AE** due date (IBT-009) required when the amount due > 0 (credit notes exempt); **IBR-134-AE** seller VAT id (IBT-031) required on tax invoices; **IBR-132-AE** a VAT identifier (TRN) is 15 digits; **IBR-135-AE** buyer VAT id (IBT-048) **or** buyer identifier (IBT-046): the buyer TRN alone is not mandatory. Endpoint scheme for the UAE: **0235**.
  - **Peppol MLS 1.0.0** (22 May 2025): `CustomizationID` `urn:peppol:edec:mls:1.0`, `ProfileID` `urn:peppol:edec:mls`; **AP** delivered to C4 with confirmation, **AB** delivered without confirmation, **RE** rejected (not conformant, or the delivery failed), the only negative code; reasons **BV** business rule violation (fatal), **BW** (warning), **FD** failure of delivery, **SV** syntax violation: https://docs.peppol.eu/edelivery/specs/mls/v1.0.0/mls/spec/ and https://docs.peppol.eu/edelivery/specs/mls/v1.0.0/mls/trn-mls/codelist/StatusReasonCode/
  - **UAE dates, Ministerial Decision 244/2025** (https://mof.gov.ae/wp-content/uploads/2025/09/Ministerial-Decision-No.-244-of-2025-on-the-Implementation-of-the-Electronic-Invoicing-System.pdf): pilot from **1 Jul 2026**, voluntary adoption from 1 Jul 2026; revenue **≥ AED 50M**: appoint an ASP by 31 Jul 2026, mandatory **1 Jan 2027**; **< AED 50M**: ASP by **31 Mar 2027**, mandatory **1 Jul 2027**; government entities: ASP by 31 Mar 2027, mandatory 1 Oct 2027; B2C excluded until a further decision. **Amended** (MoF news, 10 May 2026, https://mof.gov.ae/en/news/ministry-of-finance-announces-targeted-amendments-to-einvoicing-system-decisions/): the ≥ AED 50M ASP deadline moved to **30 Oct 2026**; go-live unchanged. Scope: MD 243/2025 (https://mof.gov.ae/wp-content/uploads/2025/09/Ministerial-Decision-no.-243-of-2025-on-the-Electronic-Invoicing-System.pdf, not read in detail).
  - **Standard Webhooks spec v1.0.0** (https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md): headers `webhook-id`, `webhook-timestamp`, `webhook-signature`; signed content `id.timestamp.body`; `v1,<base64 HMAC-SHA256>`, a space-separated list (zero-downtime rotation); secret `whsec_` + base64 of 24-64 random bytes; `webhook-id` is the idempotency key (the same on every retry); 2xx = success, retries with backoff over days. **The spec gives no tolerance number** ("some allowable tolerance"): 5 minutes is the reference libraries' value and our decision.
  - **Not confirmed:** the number of the 2026 amending decision; UAE-specific MLS codes; whether buyers must send Invoice Responses (business level). SECONDARY only (RSM): penalties AED 5,000 + 5,000 a month (Cabinet Decision 173/2026).
- **Context:** large UAE companies must e-invoice from 1 Jan 2027, the mid-market from 1 Jul 2027 (ASP chosen by 31 Mar 2027). For AR the question is "did the e-invoice go through?": a rejected e-invoice is not a valid tax invoice, so chasing payment for it is wrong. The tenant's ERP and ASP send the invoice; we hear the status back.
- **Decision:**
  - **Checks in code before anything leaves** (`einvoice/pint_ae.py`): our invoice is built as PINT AE 380 and checked against our own data: identifiers, number, dates, currency (AED only: our scope), due date (IBR-127-AE), seller/buyer TRN (format; the buyer's must be the customer's), and **every total in exact cents** (BR-CO-10/13/14/15/16/17, BR-S-08). A VAT-inclusive total that no net + 5% VAT reaches exactly (AED 24,085.00) keeps the amount due exact with **IBT-114, the payable rounding amount** (-0.01). Not the full official schematron (the ASP runs it).
  - **Status = Peppol MLS** (AB → `received`, AP → `accepted`, RE → `rejected` + reason), with a **precedence table**: the first final code wins; a late AB is `stale`; a contrary final code is a `conflict`, recorded and audited, never applied. A resubmission is a new document. **AP is never payment** (the 0.3 finding): the invoice's status never changes because of an MLS.
  - **The ASP calls us** at `POST /webhooks/einvoice/{connection_id}` signed per **Standard Webhooks** (5-minute window both ways, constant-time compare, 1-2 active secrets, sealed per connection), each `webhook-id` once per tenant (`einvoice_webhook_receipts`), body ≤ 512 KB, XML through defusedxml. The tenant comes from the URL's connection (a SECURITY DEFINER lookup), **never from the body**.
  - **RE effects in the webhook's transaction (ADR-006):** one AR task per submission, audit, outbox `einvoice.rejected`; the collections relay wakes the invoice's case, whose `evaluate` pauses it (`einvoice_rejected`) while the invoice's latest decided submission is rejected; an accepted resubmission ends the pause and closes the task. No new workflow (`EInvoiceStatus` in §9.4 is not needed: the work is one short transaction).
  - **A mock ASP** (`mock://asp`, an in-process ASGI app, dev and test only) behind the `EInvoiceProvider` interface; a real ASP is a new adapter.
- **Alternatives:** our own HMAC header scheme (the earlier BLUEPRINT line): works, but Standard Webhooks is what webhook senders already speak, with rotation and idempotency defined; polling the ASP's API for statuses: simpler to secure, but minutes late and N calls per open document; the official schematron (XSLT via Saxon): complete, but a Java/C dependency on the laptop for checks the ASP repeats anyway; trusting a tenant id in the body: one forged body away from writing into another tenant.
- **Consequences:** the demo works end to end with $0 and no outside account; a wrong buyer TRN or a total off by a cent never leaves; reminders stop for an invoice that isn't a valid tax invoice yet. **Limits (honest):** our builder fills only what our checks and the corpus need (no BTAE-07/08/10, no allowances); the endpoint id is the TRN as in the corpus (the spec's 0235 address is the 10-digit TIN); the e-invoice XML is not stored (only its SHA-256); credit notes are not sent to the ASP yet: the CreditNoteSaga treats the invoices-only mock as "not connected" (its 3.7 path is unchanged); a "buyer TRN mismatch" against the buyer's own records is strictly a business-level answer (Invoice Response), modelled here as an MLS RE/BV the way the corpus does (INV-2026-0016).
- **Removal / re-evaluation trigger:** the first real ASP (its webhook scheme, its status API, whether it forwards Invoice Responses); a tenant that invoices in another currency; PINT AE 1.1 or new identifiers; the credit-note path (a 381 document and the webhook signalling the saga).

## ADR-030: MCP server: Streamable HTTP, our API as the OAuth 2.1 authorization server, six tools, two scopes
- **Status:** Accepted (the user's decisions 1-9 of 1 Dec 2026, phase 4.4). Amends BLUEPRINT §2.1 (`mcp` as built), §4.3 (two lookups), §5.1 (three tables), §11.2 (the OAuth endpoints), §12.5 (new), §17 (A6), systemdesign §8.4 (the tool list as built).
- **Verified facts (read 1 Dec 2026 on the official pages):**
  - **The current MCP specification is `2026-07-28`** (https://modelcontextprotocol.io/specification/versioning): stateless; every request carries its version in `_meta` and in the `MCP-Protocol-Version` header; `server/discover`; the `initialize` handshake belongs to `2025-11-25` and earlier.
  - **Streamable HTTP in 2026-07-28** (https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http): one endpoint, POST only; **the GET stream and `Mcp-Session-Id` are removed** (a server for this revision answers GET/DELETE with 405 and ignores a session header); each request is answered with JSON or a request-scoped SSE stream; headers `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` (400 `HeaderMismatch` -32020 when they disagree with the body); "Servers **MUST** validate the `Origin` header … If the `Origin` header is present and invalid, servers **MUST** respond with HTTP 403"; a local server **SHOULD** bind to 127.0.0.1.
  - **Authorization** (https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization and its pages `authorization-server-discovery`, `client-registration`, `security-considerations`): OAuth 2.1 (draft-ietf-oauth-v2-1-13); the MCP server **MUST** serve RFC 9728 Protected Resource Metadata (with `authorization_servers`) and point to it with `WWW-Authenticate: Bearer resource_metadata=…` on a 401 or at the well-known paths (path-inserted first, then the root); it SHOULD put `scope` in the challenge; 403 `insufficient_scope` for step-up; the AS **MUST** offer RFC 8414 or OIDC discovery; a client **MUST** refuse an AS whose metadata lacks `code_challenge_methods_supported` and **MUST** use S256; clients **MUST** send `resource` (RFC 8707, the server's canonical URI) in both requests; servers **MUST** validate the audience and "**MUST NOT** accept or transit any other tokens" (no passthrough); the AS **MUST** rotate refresh tokens for public clients and SHOULD issue short-lived access tokens; redirect URIs exact-matched, localhost or https; AS endpoints over HTTPS; the AS SHOULD send `iss` (RFC 9207) and then advertise `authorization_response_iss_parameter_supported`; the authorization screen MUST show the redirect URI's host and SHOULD warn for localhost-only redirect URIs.
  - **Client registration:** Client ID Metadata Documents **SHOULD** (AS and client); a client tries pre-registration first; **Dynamic Client Registration is deprecated as of 2026-07-28** (kept at least 12 months).
  - **Tools** (https://modelcontextprotocol.io/specification/2026-07-28/server/tools): `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) are untrusted hints; with an `outputSchema`, `structuredContent` MUST conform and SHOULD also come as serialized JSON in a text block; the list MAY vary by the caller's authorization; servers MUST validate inputs, enforce access control, rate-limit and sanitize outputs.
  - **Python SDK `mcp` 2.3.0**, uploaded 2 Oct 2026 (https://pypi.org/project/mcp/2.3.0/), speaks 2024-11-05 … 2025-11-25 (handshake) and 2026-07-28. GitHub advisories (https://github.com/modelcontextprotocol/python-sdk/security/advisories), **all fixed at or before 2.2.0**: GHSA-84m7-p3x7-pcfv (sessions never reclaimed, 2.2.0), GHSA-fmmv-w9g8-j3gc (unbounded bodies, 2.1.0), GHSA-w4fh-qvv9-3v23 (bearer auth accepted tokens of another resource, 2.2.0), GHSA-qx49-fqc8-xw99, GHSA-5h93-6whr-6q8j, GHSA-rwrf-2pqf-9j8j (client side, 2.2.0); GHSA-jpw9-pfvf-9f58, GHSA-hvrp-rf83-w775, GHSA-vj7q-gjh5-988w, GHSA-9h52-p55h-vw2f fixed in 1.x. **No open advisory against 2.3.0.** New transitive packages: `sse-starlette` held at 3.7.0 (3.7.1 was 9 days old), `python-multipart` 0.0.34 (15 days; its advisories are all < 0.0.31), `jsonschema` 4.26.0, `mcp-types` 2.3.0, `pywin32` (Windows only).
  - **Claude Code** (https://code.claude.com/docs/en/mcp): `claude mcp add --transport http <name> <url>`; OAuth for remote servers through `/mcp` or `claude mcp login <name>`; `--client-id` (a public client: no `--client-secret`) with `--callback-port` makes the redirect `http://localhost:PORT/callback` (exact match; v2.1.229 sent `127.0.0.1`, v2.1.231 restored `localhost`); it also supports CIMD and DCR; it reads RFC 9728 first, then RFC 8414; its v2 client runtime speaks 2026-07-28, v1 the 2025-11-25 handshake (`MCP_SDK_GENERATION`); on v2, OAuth token endpoints must be https or localhost.
- **Context:** the BUILD_PLAN's 4.4 proof is "Claude Desktop/Code connects and queries aging"; 4.7's Demo 4 ends with "ask Claude via MCP: what's overdue for TechMart?". An assistant connected to AR data is a new door into a tenant: it must open only for a person, only to what that person may see, never into another tenant, and never send or apply anything.
- **Decision:**
  - **The SDK for the protocol, our code for authorization** (the 2.7 OIDC / ADR-026 rule): the official SDK is maintained, pinned and has no open advisory, so it speaks the protocol (both eras, tool schemas, structured output). The **authorization server is ours, in the API**: it reuses our login, our ES256 key, the 1.4a refresh pattern and our audit; the SDK's AS helpers would run it inside the MCP process with a second token store. The SDK's bearer middleware is not used either: our gate needs the scope in the challenge, the per-request grant check and our limiter.
  - **Transport:** a separate process (`make mcp`, 127.0.0.1:8001, `/mcp`), the SDK **stateless with JSON responses**: no session to leak or pile up (the GHSA-84m7 / GHSA-jpw9 class), any replica answers, both protocol eras served; GET/DELETE → 405. One more process (~100 MB), started only for MCP work.
  - **The gate**, in order: Origin (allowlist; absent is fine) → POST → the MCP bearer token (`typ at+jwt`, `iss` = our AS, **`aud` = `MCP_RESOURCE_URL`**) → the grant still live (not revoked; user active, unlocked, same role; tenant active) → A6 (60/min per user + client) and A2 → body ≤ 256 KB → 403 `insufficient_scope` for a propose call without `mcp:propose` by a role that could have it. 401 challenges carry `resource_metadata` and `scope="mcp:read mcp:propose"`.
  - **Authorization server:** pre-registered **public** clients (default `cashflow-claude-code` = `http://localhost:8721/callback`, exact); PKCE **S256 only**; `resource` required and equal to the MCP URI (`invalid_target`); the request sealed (AES-GCM with `SSO_FLOW_KEY` and its own AAD, 10 min) for the **consent screen in our web app** (who, role, tenant, client, scopes, redirect host, a localhost warning; Allow/Deny audited); the code **60 s, single use** (a replay revokes the grant); access token **15 min**; refresh **7 days, rotated**, a reused one revokes the grant (the family); a role change or a disabled user ends the grant at refresh and at the next MCP request; **web logout revokes the user's grants**; RFC 7009 revocation; RFC 9207 `iss`; RFC 8414 metadata (`code_challenge_methods_supported: ["S256"]`, no `registration_endpoint`, `client_id_metadata_document_supported: false`).
  - **Scopes:** `mcp:read` (needs READ_DATA), `mcp:propose` (needs APPROVE); **effective rights = scope ∩ role ∩ tenant** (RLS from the token's `tid`; no tool takes a tenant).
  - **Tools:** `aging_summary`, `customer_overview`, `find_invoice`, `dispute_status`, `collection_cases` (read-only hints) and `propose_reminder` (not read-only, not destructive). Structured output with an output schema + a short summary + the JSON as text; amounts as strings with a currency; paginated (≤ 50); customer lookup code → exact name → exact alias → partial (several = `ambiguous` with candidates, never a guess); customer-controlled strings through `security/untrusted.data_text` (bidi/zero-width shown as `[U+202E]`, controls removed, capped); no email text, no dispute notes, no recommendation text (ADR-008). Every call: audit `mcp.tool_called` (user, client, tool, argument **sizes**, result bytes, duration, outcome) + an OTel counter.
  - **`propose_reminder`** never drafts, sends or jumps the cadence: with the case's own rules (read-only) it answers `waiting` / `not_due` (with the date) / `not_possible` (with the reason), or, only when a step is due now, writes `collection.reminder_requested` (audit + outbox) → the relay signals `case_changed` → the 4.1 workflow drafts → a person approves in the app.
- **Alternatives:** the SDK's authorization server (`OAuthAuthorizationServerProvider`): a second login and token store; mounting MCP in the API process: one process less, but an assistant's load and bugs share the web app's; stateful sessions: needed only for server-to-client requests we don't make; CIMD now: the AS fetching client-chosen URLs (an SSRF surface) for a proof that one pre-registered client covers; accepting our API tokens at MCP: the passthrough / confused-deputy pattern the spec forbids.
- **Consequences:** one consent per person and client; revocation acts at the next request (one indexed read per MCP request); $0 (no model in our system for this phase). **Honest limits:** pre-registered clients only (Claude Desktop or another client needs an `MCP_OAUTH_CLIENTS` entry); http only on localhost (prod refuses non-https: the API switches MCP authorization off and the `mcp` process won't start); `propose_reminder` can't bring a step forward (no cadence jump: recorded, not built); no `subscriptions/listen`.
- **Removal / re-evaluation trigger:** a second real client that can't be pre-registered (build CIMD with a domain allowlist and SSRF guards); an MCP revision that changes authorization; an SDK advisory without a fix (pin back or own the transport); a customer IdP that must be the AS (we become a resource server validating its tokens' audience).

## ADR-031: OpenRouter as a third gateway provider (global tier only)
- **Status:** Accepted (2 Dec 2026; the user's request: the Anthropic account has no credit, the OpenRouter account has). Amends ADR-007 (the `global` tier's providers) and BLUEPRINT §13.3.
- **Verified facts (read 2 Dec 2026 on openrouter.ai: the official docs and OpenRouter's public API):**
  - **Endpoint:** `POST https://openrouter.ai/api/v1/chat/completions`, OpenAI-compatible, `Authorization: Bearer <key>` (https://openrouter.ai/docs/api/reference/overview). `HTTP-Referer` / `X-OpenRouter-Title` are optional; we send neither (they would name the project to an outside service).
  - **Model ids** (GET https://openrouter.ai/api/v1/models and `/api/v1/models/anthropic/<id>/endpoints`): `anthropic/claude-sonnet-5.5` (snapshot `-20260928`) and `anthropic/claude-haiku-5.5` (`-20261007`). Each is served by five endpoints: **Anthropic** (slug `anthropic`), Amazon Bedrock, Google Vertex, Azure, Claude Platform on AWS. The Anthropic endpoint supports `response_format`, `structured_outputs`, `tools`, `tool_choice`, `reasoning`, `reasoning_effort`. Prices = Anthropic's: Sonnet $2 / $10 per 1M, Haiku $0.10 / $0.50 (above 100K prompt tokens $0.50 / $2.50); cache write 1.25x; cache read **Sonnet $0.10** / Haiku $0.01 per 1M.
  - **Provider routing** (https://openrouter.ai/docs/guides/routing/provider-selection): `provider.only` (allowed slugs), `allow_fallbacks` (default `true`), `require_parameters` (default `false`: an endpoint may *ignore* a parameter), `data_collection` (`"allow"` default, or `"deny"`: only providers that don't store or train on the data), `zdr` (only Zero-Data-Retention endpoints). The account's own settings are a ceiling the request can only narrow; no matching endpoint gives a 404.
  - **ZDR** (https://openrouter.ai/docs/guides/features/zdr, GET `/api/v1/endpoints/zdr`): the ZDR list holds Bedrock and Vertex for both models, **not Anthropic's own endpoint**, so `zdr: true` with `only: ["anthropic"]` leaves nothing.
  - **Structured output** (https://openrouter.ai/docs/guides/features/structured-outputs): `response_format: {type: "json_schema", json_schema: {name, strict: true, schema}}`; support is per endpoint, and `require_parameters: true` keeps the request off endpoints without it.
  - **Prompt caching for Claude** (https://openrouter.ai/docs/guides/best-practices/prompt-caching): explicit `cache_control` on content blocks (up to 4 breakpoints) or a top-level `cache_control` (automatic, moves with the conversation); 5 min by default, `ttl: "1h"` optional; minimum 512 tokens on the 5.5 models; write 1.25x, read 0.1x (5 min). Reported as `usage.prompt_tokens_details.cached_tokens` and `.cache_write_tokens`.
  - **Usage and cost** (https://openrouter.ai/docs/guides/administration/usage-accounting): always in the response (`usage: {include: true}` is deprecated): `prompt_tokens` (**includes** the cached and written tokens: confirmed live, the reported cost only adds up that way), `completion_tokens`, `cost` (credits; the base currency is USD), `cost_details.upstream_inference_cost`. Account totals: GET `/api/v1/key` (`usage`, `usage_daily`, `limit_remaining`; https://openrouter.ai/docs/api/reference/limits).
  - **Errors** (https://openrouter.ai/docs/api/reference/errors-and-debugging): 400, 401, **402 insufficient credits**, 403 (moderation or guardrail), 408, 429, 502 (model down), 503 (no provider meets the routing). A failure after the upstream accepted the request comes back as **HTTP 200 with an `error` body**. `finish_reason` is one of `stop`, `length`, `tool_calls`, `content_filter`, `error`, plus `native_finish_reason` (Anthropic's own: `end_turn`, `tool_use`, `refusal`). A 402 with `limit_source = openrouter_in_flight_budget` may be retried after `Retry-After`.
  - **Reasoning** (https://openrouter.ai/docs/guides/best-practices/reasoning-tokens): `reasoning: {effort}` maps to Claude's effort (`low` to `max`); in a tool loop, `message.reasoning_details` must be sent back unchanged.
  - **Fees and limits** (https://openrouter.ai/docs/faq and the limits page): **no markup** on inference; a **5.5% fee ($0.80 minimum) when buying credits** (crypto 5%). Paid models have **no platform request cap**; upstream 429s still apply.
- **Context:** the Anthropic account answers HTTP 400 "credit balance is too low", which blocks the 4.1 collections recording (and any live demo). The OpenRouter account has credit. The models must stay Anthropic's (every recording, prompt and eval so far is Claude), and the residency rules must not bend.
- **Decision:**
  - **A third adapter, `providers/openrouter.py`**, on the already pinned `openai` SDK pointed at OpenRouter's base URL (same timeouts, same 2 SDK retries on 408/409/429/5xx; **402 is permanent, never retried**). It implements `complete` and the 3.6 tool turn (`complete_turn`); turns come back in Anthropic's block shape, so the fixture keys and the dispute agent don't care which provider answered.
  - **Every request is pinned:** `provider = {only: ["anthropic"], allow_fallbacks: false, require_parameters: true, data_collection: "deny"}`. Anthropic's own API or an error: never Bedrock, Vertex or Azure, never an endpoint that would ignore our schema. **`zdr` is not set** (it would exclude the only endpoint we allow), so the data posture is our direct Anthropic adapter's (Anthropic's API policy) plus OpenRouter as a processor in between. The answer's `provider` field is checked: anything but Anthropic is a permanent error, and that answer is not used.
  - **`global` tier only.** `models.toml`: `global = ["anthropic", "openai", "openrouter"]`; the catalog refuses `openrouter` in a `uae_*` tier at start (`GLOBAL_ONLY_PROVIDERS`), and a test proves a UAE tenant is never sent to it, even when it is the primary.
  - **`LLM_GLOBAL_PRIMARY=anthropic|openrouter`** (default `anthropic`) moves that provider to the front of the `global` tier; the rest keeps its order (`openrouter`, then `anthropic`, then `openai`). It can only reorder the tier, never add to it or touch another tier (`Catalog.with_global_primary`). `OPENROUTER_API_KEY` is an optional `SecretStr` (empty = no adapter).
  - **Cost:** `llm_usage.cost_usd` = OpenRouter's reported `usage.cost` (the real charge); a response without one is priced from the catalog. The eval gate's live-equivalent cost uses the catalog (the OpenRouter entries = OpenRouter's list), so both agree.
  - **Recordings** keep their format: the fixture key has no provider, so an OpenRouter recording replays in CI with no key, and the Anthropic recordings replay unchanged. A recording names `openrouter` and `anthropic/claude-...` as its provider and model.
- **Alternatives:** wait for Anthropic credit (blocks 4.1 and the demo); Amazon Bedrock directly (another account, IAM and a new SDK for the same models); OpenRouter with `zdr: true` (forces Bedrock or Vertex: another upstream than the one our recordings and prompts were made on); OpenRouter unpinned (its own route choice, silent fallbacks to other clouds, possibly an endpoint that ignores the schema); OpenAI as the primary (other models: every recording and eval would change).
- **Consequences:** a second paid path to the same models, switched with one setting; a fallback that helps with **account** problems (credit, key, rate limit), not with an Anthropic outage (the upstream is the same). One more company sees the prompts (OpenRouter, US), allowed only because `global` tenants already accept US processing. Cost: the same token prices plus the 5.5% credit fee. **Measured (2 Dec 2026):** the 4.1 eval's 36 Sonnet drafts for $0.1369, the reported cost equal to the catalog price to the micro-dollar; caching worked (1,817 tokens written once, 63,595 read); a Haiku tool turn and its final answer worked live; upstream `Anthropic` on every call.
- **Removal / re-evaluation trigger:** Anthropic credit restored and no second path wanted (set the primary back; keep or remove the adapter); OpenRouter changes its routing, data or ZDR terms (re-verify; a ZDR Anthropic endpoint would let us add `zdr: true`); the 5.5% fee matters at volume (go direct). A `uae_*` tier never gets it.

## ADR-032: The 4.5 observability stack (OTel Collector → Prometheus, Loki, Tempo, Grafana) moves from M4 to the cloud milestone (6.6b)
- **Status:** Accepted (2 Dec 2026; the user chose option A). Amends ADR-020 (when the stack arrives) and ADR-024 (Jaeger stays the laptop viewer longer). BUILD_PLAN 4.5 → **6.6b**.
- **Context:**
  - **The laptop has 8 GB.** The rule is `core` + at most one other profile (systemdesign §13); the planned `core + obs` stack (Collector, Prometheus, Loki, Tempo, Grafana) was estimated at ~3 GB on top of `core`, the same order as `core + events` (M5). On 2 Dec the laptop again reaped processes under low memory (one heavy thing at a time is already the working rule: BUILD_LOG #019, the "one process at a time" note). A five-container stack next to Postgres, Temporal, the API, the workers and the browser would make every later local session fragile.
  - **What we already have** (and keeps working):
    - **Traces:** every process exports OTLP to one endpoint (ADR-024): Jaeger 2.23.0 on the laptop (`make obs-up`, ~150 MB); the full chain HTTP → DB → workflow → activity → LLM was proven in 2.5 (85 spans, `docs/proofs/2.5/`).
    - **LLM spans:** Langfuse Cloud EU gets the `chat` spans of `global`-tier tenants only, with our cost and no prompt text.
    - **Cost per tenant:** `llm_usage` (one row per gateway call: tenant, prompt version, tokens, `cost_usd`, latency, status) and the per-tenant Redis spend counter; `make demo-cost` reads it.
    - **Business metrics:** the 4.6 dashboard (DSO, aging, auto-apply rate with counts, queue health), the same numbers the MCP tools return.
    - **Quality:** the eval gate (2.6) on every PR.
  - **What is deferred:** the OTel Collector; Prometheus metrics and PromQL; Loki for logs; Tempo for traces; Grafana dashboards for **SLOs** (availability and latency with error budgets), agents (calls, repairs, fallbacks, refusals), **cost per tenant in Grafana** and queue / consumer lag; alerting.
  - **Why the cloud cluster is the right place:** the stack is meant for a running system, not for a laptop we start and stop. M6 builds the Helm chart (6.2), GitOps (6.3) and the EKS deploy (6.6); the same Helm-installed stack (Collector + kube-prometheus-stack, Loki, Tempo, Grafana) then watches real pods, and the code doesn't change (the OTLP endpoint is a setting: ADR-024). The competition's hosted demo (08_SUBMISSION_PLAN §3) is in the cloud too.
- **Decision:**
  - **4.5 is moved to M6 as phase 6.6b**, right after 6.6 (deploy to EKS via ArgoCD): the stack installed by Helm/ArgoCD into the demo cluster; the OTLP endpoint switches from Jaeger to the Collector; dashboards for SLOs (API availability and p95 latency, workflow and outbox lag), agents (model calls, repairs, template fallbacks, refusals by prompt version) and cost per tenant (from `llm_usage` and GenAI spans); one alert; screenshots during the session, then `terraform destroy` (cloud only for demo sessions).
  - **M4 closes without 4.5.** Nothing is removed: Jaeger (`make obs-up`) stays the laptop trace viewer, Langfuse stays for global-tier LLM spans, `llm_usage` + `make demo-cost` stay the cost source, the 4.6 dashboard stays the business view.
  - No claim of SLO dashboards, PromQL or Grafana is made in the deck, video or interviews until 6.6b's proof exists (proof tracker).
- **Alternatives:**
  - **Build the full stack on the laptop now (option B):** ~3 GB more on an 8 GB machine that already reaps processes; it would run alone (no `core` workload to watch), so the dashboards would show nearly nothing.
  - **A slim local version (Prometheus + Grafana only, ~0.5–0.7 GB):** possible, but a second, different setup to maintain before the real one; kept as the fallback below.
  - **A managed service (Grafana Cloud free tier):** sends metrics and logs to a third party outside the tenant's tier; the same residency problem ADR-024 solved for Langfuse.
- **Consequences:** M4 is done without an SLO story; "how do you know it's healthy?" is answered today with traces, `llm_usage`, the eval gate and the 4.6 dashboard, and honestly says the SLO dashboards come with the cluster. One more phase in M6, which is already the longest milestone.
- **Removal / revisit trigger:** (1) a machine with ≥ 16 GB RAM, or a cloud session that runs before M6: build 6.6b there earlier; (2) **M6 slips past the competition deadline (4 Jan 2027)** or the cloud sessions are dropped: build the slim local version (Prometheus + Grafana, `obs` profile, one heavy thing at a time) so the SLO story exists somewhere; (3) a design partner asks for SLOs: move it ahead of the rest of M6.

## ADR-033: Kafka (KRaft) + Kafka Connect with Debezium's outbox event router as the optional events backend (M5)
- **Status:** Accepted (2 Dec 2026, phase 5.2). Implements ADR-006's "then Debezium, then Kafka" step; BLUEPRINT §10.4. `EVENTS_BACKEND=postgres` stays the default and the only backend `core` needs.
- **Verified facts (official sources, read 2 Dec 2026):**
  - **Apache Kafka** (https://kafka.apache.org/community/downloads/): supported releases **4.4.0 (22 Oct 2026)**, **4.3.2 (23 Oct 2026)**, 4.2.2 (29 Sep 2026). Both 4.4.0 and 4.3.2 are older than our 14-day rule.
  - **The official image** `apache/kafka` (https://kafka.apache.org/43/getting-started/docker/; https://github.com/apache/kafka/blob/4.3/docker/examples/README.md): JVM image since 3.7.0; with no config it runs the default single-node KRaft combined config; **with environment variables every required property must be given**; names = `KAFKA_` + the property with `.`→`_`, `_`→`__`, `-`→`___`; `CLUSTER_ID` is a base64 UUID; `KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR` must be set to 1 on one node (default 3). The repo's `single-node/plaintext` compose example is the template we followed (`KAFKA_PROCESS_ROLES=broker,controller`, `KAFKA_CONTROLLER_QUORUM_VOTERS`, `KAFKA_CONTROLLER_LISTENER_NAMES`, separate internal and host listeners). Heap: `KAFKA_HEAP_OPTS` (the start script's default is 1 GB). `apache/kafka:4.3.2` exists for amd64 and arm64 (`docker manifest inspect`, 2 Dec).
  - **Debezium** (https://debezium.io/releases/ and https://debezium.io/releases/3.7/): **3.7.1.Final (6 Nov 2026) is the latest stable**; 3.6.4.Final (10 Nov) is the previous series; 3.8 is Alpha (development). 3.7: Kafka Connect 3.1+, **PostgreSQL 14–18** with `pgoutput`, Java 17+. Our Postgres is 18 (`pgvector/pgvector:0.8.7-pg18`).
  - **The Connect image** is published on **quay.io** (`quay.io/debezium/connect:3.7.1.Final` exists; `debezium/connect:3.7.1.Final` on Docker Hub does not: `docker manifest inspect`, 2 Dec). It bundles **Kafka 4.3.1** (https://github.com/debezium/container-images, `kafka/3.7/Dockerfile`: `ARG KAFKA_VERSION=4.3.1`). Env: `BOOTSTRAP_SERVERS`, `GROUP_ID`, `CONFIG/OFFSET/STATUS_STORAGE_TOPIC`, `HEAP_OPTS` (default `-Xms256M -Xmx2G`), `OFFSET_FLUSH_INTERVAL_MS` (default 60 s), `CONNECT_*` → worker properties (`connect/3.7/README.md`).
  - **Postgres connector** (https://debezium.io/documentation/reference/3.7/connectors/postgresql.html): `plugin.name=pgoutput`; `publication.autocreate.mode=disabled` = the publication must exist (creating one needs CREATE on the database and **ownership** of the tables, so pre-creating it is recommended); `slot.name` (default `debezium`); `snapshot.mode=no_data` = never snapshot, stream from the stored LSN or the slot's creation; `heartbeat.interval.ms` (default 0) lets the connector confirm positions; **`heartbeat.action.query`** is the documented fix when the captured database is quiet and other databases on the same server write WAL ("WAL disk space consumption"); `message.prefix.exclude.list` drops logical decoding messages by prefix (pgoutput, PG 14+); `lsn.flush.mode=connector_and_driver` is a Technology Preview (not used); `jsonb` / `uuid` / `timestamptz` arrive as strings (`io.debezium.data.Json`, `Uuid`, `ZonedTimestamp`); the user needs `REPLICATION` + `LOGIN`; `slot.drop.on.stop` default false.
  - **Outbox event router** (https://debezium.io/documentation/reference/3.7/transformations/outbox-event-router.html): `table.field.event.id` (emitted as the **`id` header**), `table.field.event.key`, `table.field.event.payload`, `table.fields.additional.placement` (`column:header|envelope:alias`), `table.expand.json.payload` (+ `JsonConverter`), `table.json.payload.null.behavior` (`ignore` default, or `optional_bytes`), `route.by.field`, `route.topic.replacement` (default `outbox.event.${routedByValue}`), `table.op.invalid.behavior` (UPDATEs: `warn` default); **DELETEs are filtered out**.
  - **Postgres** (https://www.postgresql.org/docs/18/runtime-config-wal.html and https://www.postgresql.org/docs/18/runtime-config-replication.html): `wal_level` (`replica` default; `logical` adds logical decoding) **only at server start**; `max_wal_senders` and `max_replication_slots` default **10**, server start; **`max_slot_wal_keep_size`** default -1 = a slot may retain **unlimited** WAL; when set, a slot whose `restart_lsn` falls further behind loses the WAL it needs. PG 18 also has `idle_replication_slot_timeout` (0 = off; not used).
- **Decision (as built, phase 5.2):**
  - **Versions:** broker `apache/kafka:4.3.2`, Connect `quay.io/debezium/connect:3.7.1.Final`. **Why 4.3.2 and not 4.4.0:** the Connect runtime inside the Debezium image is Kafka 4.3.1; a 4.3.x broker keeps the broker, Connect and the CLI tools on one line, and 4.3.2 is that line's newest patch; 4.4 adds nothing we use. Revisit with the Debezium release that moves to Kafka 4.4.
  - **Compose profile `events`** (`make events-up` / `events-down`; never started by `make up`): one KRaft **combined** node (broker + controller, no ZooKeeper), listeners `kafka:19092` (containers) and `localhost:9092` (host), **RF 1, 3 partitions** (`topic.creation.default.*` on the connector; `auto.create.topics.enable=false`), retention 7 days. **Heap caps:** Kafka `-Xms256m -Xmx256m` in a 512 MB container (measured 355–380 MB incl. page cache); Connect `-Xms128m -Xmx320m` in 640 MB with `plugin.discovery=service_load` (Connect itself suggested it: every Debezium plugin has a ServiceLoader manifest; measured 485 → **300 MB**). `events-up` stops temporal, s3 and redis (the profile runs with Postgres alone).
  - **Postgres (always on, Compose `command`):** `wal_level=logical`, **`max_slot_wal_keep_size=1GB`**; the other defaults kept. One Postgres restart the first time; `core` and CI run the same Postgres (CI's integration job proves `core` unchanged).
  - **Least privilege:** role `cashflow_debezium` = LOGIN REPLICATION NOSUPERUSER NOBYPASSRLS, CONNECT on `cashflow`, USAGE on `public`, **SELECT on `outbox` only** (`deploy/compose/postgres/create-debezium-role.sh`, password `CASHFLOW_DEBEZIUM_PASSWORD` from `.env`). The **publication** `cashflow_outbox` is created by migration 0026 (the migrator owns the table): **`FOR TABLE outbox WITH (publish = 'insert')`**, so the poller's `UPDATE … dispatched_at` and any cleanup `DELETE` never reach Kafka.
  - **Connector** (`deploy/compose/debezium/cashflow-outbox.json`, registered idempotently with `PUT /connectors/{name}/config`): slot `cashflow_outbox`, `snapshot.mode=no_data`, heartbeat 10 s **plus `heartbeat.action.query = SELECT pg_logical_emit_message(true, 'cashflow.heartbeat', '')`** with `message.prefix.exclude.list = cashflow\.heartbeat` (a tiny transactional message in our database gives Debezium a position to confirm; excluded, so never a Kafka message; no heartbeat table), offsets flushed every 10 s; the password is `${env:CASHFLOW_DEBEZIUM_PASSWORD}` (KIP-887 `EnvVarConfigProvider`), never in the JSON or the REST API. The router runs only on `cashflow.public.outbox` (a `TopicNameMatches` predicate; heartbeats pass untouched).
  - **Messages:** topic **`cashflow.<aggregate_type>`** (one topic per aggregate: every event about one item is in one ordered log; BLUEPRINT §10.2's names stay the `event_type`), **key = `partition_key`** (`{tenant}:{aggregate id}`), headers **`id`** (event id), **`tenant_id`**, **`event_type`**, **`schema_version`**, value = the §10.1 envelope (`event_id, event_type, schema_version, tenant_id, occurred_at, partition_key, aggregate_type, aggregate_id, payload`), the JSONB payload expanded to real JSON with **null fields kept** (`optional_bytes`).
  - **No double delivery:** with `EVENTS_BACKEND=kafka` the Postgres relay (`cashflow.events.run`) refuses to start, before it opens a connection. 5.2 has no Kafka consumer; the 5.3 consumers use the same `inbox` table and consumer names, so an event that reached a consumer through both roads is handled once. Outbox rows are kept in both modes (cleanup = the planned `outbox-cleanup` schedule, not built).
  - **Tools without installs:** `make kafka-topics` / `kafka-tail` run the broker image's CLI in a throwaway container on the Compose network; `make debezium-register` uses the standard library. No Kafka client library until 5.3 chooses one (with its own ADR note).
  - **Production values (not the laptop):** 3 brokers (or MSK / Event Hubs for Kafka), **replication factor 3, `min.insync.replicas=2`**, producers `acks=all` with idempotence (the producer default since Kafka 3.0), **6 partitions** per topic (BLUEPRINT §10.2), retention 7 days, Connect's internal topics RF 3; alerts on the slot's retained WAL and on `active = false`; `max_slot_wal_keep_size` sized to the disk, with the alert well below it.
- **Proof (2 Dec 2026, `make events-kafka-proof`, 11/11 PASS, `docs/proofs/5.2/`):** one approve + apply through the app's code → 2 events, each **exactly once** on its topic, in Kafka **0.3–0.6 s** after the commit, key / headers / envelope / payload equal to the row; Connect stopped, 3 changes + 40 MB of unrelated WAL, Connect started → all 6 arrived, **none twice**, step 1 not re-published; the slot held 40.8 MB while down and was **0.07 MB behind** once back. **The proof found two real defects, both fixed:** (1) the router **dropped null payload fields** (`needs_role: null`) → `table.json.payload.null.behavior=optional_bytes`; (2) the heartbeat alone **left 40 MB of other-database WAL pinned** for 2 minutes → the heartbeat message above.
- **Alternatives:** the Postgres poller only (ADR-006's default; stays); Debezium Server or embedded Debezium (no Kafka, but Kafka's replay and fan-out are the point of this step); Redpanda (one binary, lighter, but not the Kafka the market asks for; ADR-006); `publication.autocreate.mode=filtered` (needs ownership or superuser); a heartbeat table (the documented fix, but a new table and published UPDATEs); `lsn.flush.mode=connector_and_driver` (Technology Preview); `snapshot.mode=initial` (would publish the outbox's whole history).
- **Consequences:** about 0.7 GB more RAM while the profile runs (alone, with Postgres); `wal_level=logical` writes slightly more WAL everywhere; **a stopped connector pins WAL** up to 1 GB, then the slot is lost (runbook `docs/runbooks/events-kafka.md`: watch, drop, reset); switching backends needs care (runbook §6); a topic per aggregate means a consumer that wants one event type filters by header.
- **Removal trigger:** **if no consumer needs Kafka by the end of M6** (5.3's consumers still run on the poller, and neither the lakehouse (7.1) nor a BYOC customer asks for Kafka), remove the `events` profile, the connector and the role, and keep `EVENTS_BACKEND=postgres` (ADR-006's own trigger points the same way). Re-evaluate also if the 7.5 load test shows the poller keeps up at 10x our volume.

## ADR-034: Kafka-mode consumers: confluent-kafka's asyncio consumer, the shared inbox road, offsets after Postgres, retries in place, a DLQ per consumer (M5, phase 5.3)
- **Status:** Accepted (2 Dec 2026, phase 5.3; decisions approved by the user the same day). Builds on ADR-006 (outbox + inbox) and ADR-033 (Kafka + Debezium). `EVENTS_BACKEND=postgres` stays the default; `core` never needs a broker.
- **Verified facts (official sources, read 2 Dec 2026):**
  - **confluent-kafka** (https://pypi.org/project/confluent-kafka/, https://github.com/confluentinc/confluent-kafka-python/blob/master/CHANGELOG.md): **2.16.2 (18 Nov 2026)**, code identical to 2.16.1, built on **librdkafka 2.16.0**; Windows `cp313-win_amd64` wheel; ships `py.typed`. The asyncio clients `confluent_kafka.aio.AIOProducer` / `AIOConsumer` arrived in 2.12.0 (Oct 2025) and **lost the experimental label in 2.13.0** ("Remove experimental module designation for Async classes"); async context managers in 2.14.0. `AIOConsumer` runs every blocking librdkafka call in a thread pool, serialises calls (librdkafka's consumer isn't thread-safe), and runs **async rebalance callbacks on the event loop**, admitting a re-entrant `commit` from inside `on_revoke` (its source, `aio/_AIOConsumer.py`). No GitHub advisory for `confluent-kafka` or `librdkafka` (GitHub advisory database, 2 Dec 2026).
  - **aiokafka** (https://pypi.org/project/aiokafka/): 0.15.0 (28 Oct 2026), pure-Python protocol, Windows wheels, no advisory. Not taken: Confluent's client is librdkafka (the engine under most production Kafka clients, KIP-848 support, the same config names in every language), and its asyncio API is now stable.
  - **librdkafka configuration** (https://github.com/confluentinc/librdkafka/blob/v2.16.0/CONFIGURATION.md): `enable.auto.commit` and `enable.auto.offset.store` (both default true) → **false** (the offsets are ours); `auto.offset.reset` default `largest` → **earliest**; `max.poll.interval.ms` 300 000; `session.timeout.ms` 45 000; **`queued.max.messages.kbytes` default 65 536 (64 MB per consumer) → 1 024**; `isolation.level` default `read_committed`; `allow.auto.create.topics` default false; producer `enable.idempotence` default false → **true**, `acks` default -1 (all).
  - **Uber, "Building Reliable Reprocessing and Dead Letter Queues with Apache Kafka"** (https://www.uber.com/blog/reliable-reprocessing/): "Without a success response, the Kafka consumer will not commit a new offset", so one bad message blocks the ones behind it; after the retry limit the message is handed to a retry or DLQ topic and **the offset is committed**: success = a conclusive result, processed or handed off. DLQ messages can be listed, purged or "merged … back into the first retry topic" (our replay).
  - **Confluent, "Error Handling Patterns for Apache Kafka Applications"** (https://www.confluent.io/blog/error-handling-patterns-in-kafka/): stop on error (strict order, a person must step in), **dead letter queue** (the stream continues), retry topic (order **not** kept), keeping order per item when redirecting. **Dead Letter Stream** (https://developer.confluent.io/patterns/event-processing/dead-letter-stream): the DLQ "stores the event allowing it to be logged, reprocessed later, or otherwise acted upon", with the failure's context; automatic reprocessing "will often lead to reorderings", so our replay is manual.
  - **Kafka Connect's DLQ headers** (https://www.confluent.io/blog/kafka-connect-deep-dive-error-handling-dead-letter-queues/): `__connect.errors.topic`, `.partition`, `.offset`, `.connector.name`, `.class.name`, `.exception.class.name`, `.exception.message`, `.exception.stacktrace`: the model for our `dlq.*` headers (no stack trace: it can quote anything).
  - **AWS Architecture Blog, "Exponential Backoff And Jitter"** (https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/): "equal jitter" = half of each step fixed, half random.
- **Decision (as built):**
  - **One handler road for both backends:** `bus.process(sessions, handler, event, before_commit)` = one tenant transaction: `inbox` insert `(consumer, event_id)` (already there → skip the work), the handler, then the transport's own bookkeeping (Postgres: delivery `done`; Kafka: nothing), COMMIT. The handlers (`ErpWriter`, `Signaller`, `CollectionsRelay`) come from one function (`run.build_handlers`) in both modes; consumer names and inbox rows are shared, so an event that reached a consumer by both roads is handled once.
  - **Groups and topics:** one consumer group per consumer, **`cashflow.<consumer>`** (`cashflow.erp-writer`, `cashflow.signaller`, `cashflow.collections`), subscribed to the topics of its event types (`events/catalog.py`: event type → aggregate type → `cashflow.<aggregate_type>`; a unit test holds the catalog to every `add_event` call). A known event type the consumer doesn't want: commit and move on.
  - **Effectively once:** the tenant comes from the **`tenant_id` header** (`SET LOCAL app.tenant_id`; the envelope's `tenant_id` must equal it); the inbox row and the work commit together; **the Kafka offset is committed (synchronously, by hand) only after the Postgres commit**. A crash between the two → redelivery → inbox skip; a crash before the Postgres commit → nothing written → the redelivery does it once. Outside calls stay idempotent on their own (ERP `ref = event_id`; signals carry the event id).
  - **Poison messages → DLQ at once (no retry):** no or invalid `tenant_id` header, empty or unreadable JSON, not an object, no `event_type`, an event type not in the catalog, a missing or unknown `schema_version`, a header/envelope mismatch (id, tenant, type), a payload that isn't an object.
  - **Errors:** transient (`TransientConnectorError` = ERP 5xx, timeouts, 429; DB connection errors; Temporal UNAVAILABLE, DEADLINE_EXCEEDED and similar; timeouts; OS errors; **and any unknown exception**) → **retried in place after 1, 2, 4, 8, 16 s** (equal jitter: 50 to 100 % of each step; at most 31 s; 6 attempts in all); permanent (`PermanentConnectorError`, `KeyError` / `ValueError` / `TypeError`, `IntegrityError` / `DataError`: our data or a missing tenant row) → DLQ at once. Retries exhausted → DLQ.
  - **DLQ:** topic **`cashflow.dlq.<consumer>`**, **1 partition** (an offset names one message); the original key and value bytes unchanged; the original headers + **`dlq.consumer`, `dlq.original.topic`, `dlq.original.partition`, `dlq.original.offset`, `dlq.original.key`, `dlq.error.class`, `dlq.error.kind`, `dlq.error.message` (≤ 500 characters), `dlq.attempts`, `dlq.first.failure`, `dlq.last.failure`**. Published by an idempotent producer (`acks=all`); the offset moves **only after the broker acknowledged it** (a DLQ outage blocks the partition rather than losing the message). Then **one `manual_action` task** in the message's tenant per original message (`details.dlq_key = topic:partition:offset`; every consumer that dead-lettered it in `details.consumers`; assigned to `tenant_admin`). A message without a valid tenant has only the DLQ and an error log.
  - **Replay:** `make dlq-list CONSUMER=…`, `make dlq-replay CONSUMER=… OFFSET=…` → the message re-published to its **original topic** (same key → same partition), `dlq.*` headers dropped, `replayed_from` added. Every group on that topic sees it; each inbox skips what it already did. **Audited** in the tenant (`events.dlq_replayed`, actor `platform`). Refused without a valid tenant header.
  - **Ordering:** per partition (key `{tenant}:{aggregate}`). Retrying in place keeps that order. **The price: one slow message holds its partition up to ~31 s** (the other partitions keep flowing); then the DLQ unblocks it. A replayed message arrives out of order: that is why replay is a person's decision. Retry topics (Uber's design) were not taken: they give up per-item order, and our events are state changes of one item.
  - **Rebalance and shutdown:** one message at a time, so at a revoke nothing is in flight; `on_revoke` commits what is done and not yet committed (a commit refused mid-rebalance is kept and handed over there); `on_lost` drops it (the next owner redoes it; the inbox skips). Ctrl+C / SIGTERM / Ctrl+Break: stop polling, let the message in hand finish both commits, leave the group, exit; a stop during a retry wait leaves that offset alone.
  - **Process:** `make kafka-consumers` runs the three groups in **one process** on the laptop (each extra Python process ≈ 120 MB; librdkafka capped at ~1 MB pre-fetch per consumer); `CONSUMER=…` runs one (production: one Deployment per consumer, up to its topics' partition count). It refuses `EVENTS_BACKEND=postgres` (the mirror of `make events` refusing `kafka`). Missing topics are created at start (the broker has auto-create off; source topics as Debezium makes them, DLQs with 1 partition; production: infrastructure as code).
  - **Dev-only fault injection** for the proof (`CASHFLOW_KAFKA_FAULT=crash_before_db|crash_after_db|transient:N`; refused when `APP_ENV=prod`).
- **Alternatives:** aiokafka (above); the sync `Consumer` in a thread (two concurrency models in one process); `enable.auto.commit=true` with `store_offsets` after the work (background commits, slightly later: the same guarantee, less visible); retry topics with delays (Uber; order lost); infinite retries for transient errors (stop on error: one outage stops the partition until a person comes; we bound it and use the DLQ + replay); Kafka transactions / exactly-once semantics (they cover Kafka-to-Kafka only; our effect is in Postgres, so the inbox is the guard).
- **Consequences:** a dependency outage longer than ~31 s sends its partition's messages to the DLQ one by one (31 s each) instead of stopping; they wait there for a replay, each with a task. A synchronous offset commit per message costs one broker round trip (fine at our volume; batching is the lever if the 7.5 load test needs it). The catalog must grow with every new event type (the unit test fails otherwise).
- **Removal trigger:** with ADR-033's: if Kafka mode is removed, the Kafka transport, the DLQ tool and confluent-kafka go with it; `bus.process` and the handlers stay. Re-evaluate the retry policy if the 5.5 chaos drill shows a database outage flooding the DLQ (then our own database's transient errors should block instead of dead-lettering).
- **Amendment (2 Dec 2026, phase 5.5, the chaos drill; incident `docs/runbooks/incident-001.md`): a dependency outage pauses the consumer; it no longer fills the DLQ.**
  - **What the drill showed:** with the ERP down for 2 minutes and a payment every 4 s, the erp-writer retried each message ~31 s and then dead-lettered it: **5 good payments in `cashflow.dlq.erp-writer`, 5 tasks, 5 manual replays**, the first 25 s into the outage, and the messages behind still waited (lag peak 25). The consequence this ADR had written down ("a dependency outage longer than ~31 s sends its partition's messages to the DLQ one by one") was real and worse than it read: each one is a person's work, and the replays arrive out of order.
  - **Policy:** errors that say a **system** is down count on that system's circuit breaker (`events/dependencies.py`; `TransientConnectorError` → ERP; Temporal `UNAVAILABLE` / `DEADLINE_EXCEEDED` / `RESOURCE_EXHAUSTED` → Temporal; SQLAlchemy connection errors → Postgres), one breaker per system per consumer, the LLM gateway's `CircuitBreaker` class with its own values: **open after 3 consecutive failures** (always before the 6th attempt that would dead-letter), **one probe every 15 s** (resilience4j's default open wait is 60 s, Polly's break duration 5 s: 15 s bounds the extra delay after recovery at 4 probes a minute), no failure-rate rule (one message at a time). Open → Kafka `pause()` on all assigned partitions while still polling (group membership, `max.poll.interval.ms`), the message in hand held and re-tried as the half-open probe, **the failures not counted toward its attempts**; success → close, `resume()`. A message from a partition assigned during the pause is rewound (`seek`); a revoke of the held partition drops the held message uncommitted (its next owner redoes it; the inbox keeps the effect once). **Unchanged:** poison, permanent errors and invalid payloads → DLQ at once; transient errors no breaker claims (timeouts, OS errors, unknown exceptions) → the 1/2/4/8/16 s retries, then the DLQ. This also settles this ADR's own re-evaluation trigger: our database's transient errors now block instead of dead-lettering.
  - **Proof:** the same drill scenario after the fix: see `docs/proofs/5.5/` and BUILD_LOG #060 (0 dead-lettered, every payment registered once after the ERP returned). Unit tests: `test_consumer_breaker.py`.
  - **New consequences:** a dependency down for long **stops** its consumer (lag grows; alert on a pause > 10 min and on lag growing 5 min); a message that fails transiently *for itself alone* holds its consumer until a person moves it (runbook events-kafka.md §10). The 5.3 proof's replay step now uses an unattributed timeout (`CASHFLOW_KAFKA_FAULT=unattributed:6`).
  - **Also found by the drill (not this ADR's code; ADR-033's road):** after a 60 s broker kill, Kafka Connect revoked the Debezium task, could not stop it cleanly, and left the connector `UNASSIGNED` after the broker returned (slot inactive, backlog stuck) in **2 of 4** broker kills; a REST restart did not help, a container restart did. Action (open, M6): a liveness probe on the connector state + the slot's `active` that restarts Connect (Docker Compose does not restart an unhealthy container by itself, so on the laptop it is the runbook, §12).

## ADR-035: Event schemas: JSON Schema files in the repo, BACKWARD_TRANSITIVE, upcasters; no Schema Registry yet (M5, phase 5.4)
- **Status:** Accepted (2 Dec 2026, phase 5.4). Builds on ADR-006 (outbox), ADR-033 (the envelope on Kafka) and ADR-034 (consumers, DLQ). BLUEPRINT §10.2 "add fields only; a breaking change = a new `schema_version`" is now enforced by code.
- **Verified facts:**
  - **Confluent, "Schema Evolution and Compatibility"** (https://docs.confluent.io/platform/current/schema-registry/fundamentals/schema-evolution.html, read 2 Dec 2026): BACKWARD = "consumers using the new schema can read data produced with the last schema"; **BACKWARD_TRANSITIVE** = the same against **all** earlier versions; for both, "upgrade all consumers before you start producing new events". For JSON Schema under the strict policy the rules **depend on the content model**: with a **closed** model (`additionalProperties: false`) adding an optional field and widening a scalar type are backward compatible; removing an optional field, adding a required field and removing a required field are not. With an open model, adding an optional field is only *forward* compatible (an old writer may have put anything under that name).
  - **JSON Schema 2020-12** (https://json-schema.org/draft/2020-12): `examples` is an annotation; `format` is an annotation unless a validator asserts it. The `jsonschema` package (4.26.0, 7 Jan 2026, MIT; already in `uv.lock` through `mcp`) checks only the formats whose optional packages are installed, so we register our own `uuid`, `date`, `date-time` checks.
- **Decision (as built):**
  - **Files in the repo:** `backend/src/cashflow/events/schemas/<event_type>/v<N>.json`, one per type and version (32 types, all v1) + `_envelope/v1.json` (the Kafka value, §10.1). Generated once from the payloads the code really writes (the full integration suite, 12,212 events captured, + the dev DB's 293 rows) and then reviewed by hand: money as decimal strings with a pattern (`^-?[0-9]+\.[0-9]{2}$` where the code formats `:.2f`), ids as `uuid` strings, dates as `date`, enums from the code's `StrEnum`s (a unit test holds them equal), nullable where the code writes `None`, `required` = what the code always writes. Each file has a realistic `examples` entry (no personal address). `$id = urn:cashflow:event:<type>:v<N>`.
  - **Closed for producers, open for consumers.** The files say `additionalProperties: false`, and `add_event` validates every payload **strictly** against the type's current version before writing it (and stores that version in `outbox.schema_version`): a field the code writes but the contract doesn't name fails the transaction and its test. Consumers validate with every `additionalProperties` removed (tolerant reader): unknown fields (a newer producer's optional field, `_trace`) are ignored. This is why "add an optional field" is safe: the old closed contract proves no old message carries that name.
  - **Compatibility = BACKWARD_TRANSITIVE, made precise** (`make schema-check`, `events/schema_check.py`, pure Python): inside one version, new ⊇ old: **allowed** add an optional field, required → optional, widen a type (`integer`→`number`, `+null`), **widen an enum** (consumers deploy with producers here and must treat an unknown value as not theirs), drop a format / pattern / minimum, open an object; **breaking** remove or rename a field, add a required field, optional → required, change or narrow a type, narrow or add an enum, add or change a format or pattern, raise a minimum, close an object. Across versions: `v1..vN` with no gap; nothing on BASE disappears; versions below the newest are **frozen**; every older version has an **upcaster chain** to the newest and its examples + a payload synthesised from it, upcast, validate strictly against the newest. Unknown keywords are refused (the checker compares only what it understands). Inclusion is transitive, so checking each change against main's copy covers a version's whole history. CI runs it against `origin/main`.
  - **Upcasters** (`events/upcasters.py`): `upcast(type, from, to, payload)` = registered one-step functions (pure, keep unknown keys). Consumers in **both modes** read through `contracts.read_payload`: an older version is upcast, then checked; an unknown version, no upcaster, a failing upcaster or an invalid payload → `Unreadable` → **DLQ at once** (Kafka, `dlq.error.kind` = `unknown_schema_version` / `no_upcaster` / `upcast_failed` / `invalid_payload`) or **`dead` at once** (Postgres; migration 0027 makes the claim return `schema_version`). A consumer judges only the event types it wants (one it skips is never validated).
  - **Breaking change recipe:** `v<N+1>.json` + one upcaster + the producer writes the new shape, in one PR; `make schema-check` fails with "make it a new version (vN.json) + an upcaster" otherwise.
- **Proof (2 Dec 2026, `docs/proofs/5.4/`):** on a throw-away branch, renaming `connection_id` → `mailbox_id` in `ar.email.received/v1.json` → `make schema-check` **FAILS** (field removed + new required field); the same rename as `v2.json` with no upcaster → **FAILS** (no upcaster v1 → v2); + the upcaster → **OK**; editing v1 after v2 exists → **FAILS** (frozen); a v1 payload read by a consumer comes out as v2, a v3 message is `unknown_schema_version` → DLQ. The branch was deleted. The proof also found a real bug: on Windows a redirected stdout has no `→`, so the check crashed instead of reporting (fixed: UTF-8 output).
- **Alternatives:** Confluent Schema Registry (+ its serializers): the industry standard for many teams and many languages, but one more service (~300 MB JVM), a schema id in each message, and nothing it checks that a Python checker in CI can't, while every producer and consumer is one Python codebase; Avro / Protobuf (a binary format and generated classes: our events are JSON from Debezium's router, and readable bytes help the DLQ tools); Pydantic models as the contract (Python-only, no language-neutral file to hand a non-Python consumer); "add fields only" by review (the rule existed in §10.2; nothing enforced it).
- **Consequences:** every new event type needs a schema file (the catalog import and a unit test fail otherwise); every payload change shows in a JSON diff in review; `add_event` costs one cached validation (~tens of µs); a producer bug now fails loudly in the producer's own tests instead of a consumer's DLQ.
- **Removal / review trigger (the Schema Registry trigger):** move to a Schema Registry (Confluent or Apicurio, JSON Schema format, the same files registered, compatibility BACKWARD_TRANSITIVE) **when more than one team or service owns producers or consumers, or when a non-Python consumer reads the topics** (the lakehouse in 7.1, a customer's BYOC consumer). Until then the repo is the registry.
