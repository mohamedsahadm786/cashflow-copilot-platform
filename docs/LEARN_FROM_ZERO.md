# Cashflow Copilot, from zero

Re-onboarding guide, written 1 Nov 2026. You left this project six months ago, and this rebuilds the whole picture:
- the business problem
- the vocabulary
- how one invoice moves through the system
- what every tool in the stack does

Read it top to bottom once. After that, use the glossary at the end.

---

## 1. The money problem

In B2B, companies rarely pay at the till. Say Al Noor Medical buys AED 120,000 of supplies today and promises to pay in 60 days. Until that money arrives, the seller has done the work and paid its own staff and suppliers, but holds only a promise. That promise is a **receivable**. The team that chases it is **Accounts Receivable (AR)**.

In the UAE this hurts a lot:
- Atradius (2025) found **58% of UAE B2B credit sales are paid late**. The 2026 edition says about 2 in 5 invoices.
- PwC puts the average time to collect across the Middle East at about **81 days**.

Cash a company has earned but can't use is why mid-sized firms borrow, delay hiring, or go under.

| | |
|---|---|
| **What AR analysts do all day** | Match money in the bank to the right invoices. Read customer emails ("we never got the goods", "price is wrong"). Write reminder emails. Update the accounting system. Report to the finance controller. |
| **Why it is slow** | The data lives in four places that don't talk to each other: the accounting system, the sales system, the mailbox and the bank. People copy between them by hand for 2–4 hours a day. |
| **What Cashflow Copilot does** | Connects those four places. AI agents do the first pass (match, classify, draft), and every decision goes to a human to approve with one click. Goal: 30–60 minutes a day, and cash arrives sooner. |

---

## 2. Words of the trade

Ten words cover 90% of every conversation with a finance team.

| Word | Meaning |
|---|---|
| **Invoice** | The bill. It has a number (`INV-2026-0045`), an amount, an issue date and a due date. |
| **Payment terms** | How long the customer has to pay. "Net 60" means 60 days after the invoice date. Written in the contract. |
| **Overdue / aging** | Days past the due date, grouped into buckets (see below). |
| **DSO** | Days Sales Outstanding: the average number of days to turn a sale into cash. Lower is better. This is the number a CFO watches. |
| **Dunning** | Payment reminders that get firmer as the invoice ages: friendly, then firm, then urgent, then a formal final notice. |
| **Dispute** | The customer refuses to pay all or part of an invoice: damaged goods, wrong price, late delivery, wrong quantity. |
| **Credit note** | An official "we reduce what you owe" document. Most disputes end with one. |
| **Cash application** | Deciding which invoice(s) a bank payment belongs to, then marking them paid. Easy when the payment quotes the invoice number. Hard when it just says "Payment AED 78,500". |
| **Remittance advice** | An email from the customer saying "this transfer pays invoices X, Y and Z". Gold for cash application. |
| **MSA** | Master Service Agreement: the contract with each customer. It holds payment terms, penalties and rules like "damage claims within 7 days" (section 7.3 in our demo files). |

### Aging buckets

| Not due | 0–7 days | 8–30 days | 31–60 days | 60+ days |
|---|---|---|---|---|
| No action | Friendly nudge | Firm reminder | Urgent, risk of a credit hold | Formal final notice |

The dunning agent picks its tone from these buckets. They come from `corpus/dpo_data/dpo_rubric.md`.

---

## 3. ERP, CRM, the bank file and e-invoicing

These are the systems we plug into. None of them is ours. Our product sits on top and connects them.

| System | What it is | Examples |
|---|---|---|
| **ERP** (Enterprise Resource Planning) | The company's accounting brain: invoices, payments, stock, the general ledger. If the ERP says an invoice is unpaid, it is unpaid. | **Odoo** (open source and free to run locally, which is why the demo uses it), SAP Business One, Microsoft Dynamics 365 Business Central, Zoho Books, Tally |
| **CRM** (Customer Relationship Management) | The customer address book: companies, contacts, account owner, sales history. We read it to know who to email and how important the customer is. | **Salesforce**, HubSpot, Zoho CRM |
| **AR mailbox** | Where customers reply, complain and send remittance advice. | Read via the Gmail or Microsoft 365 API |
| **Bank statement file** | Every morning the bank publishes yesterday's money in and out. | Old format **MT940** (text, from the SWIFT network). Newer format camt.053 (XML). Small firms often export CSV or PDF. |

One line from the demo bank file:

```
:61:2604220422C78500,00NTRFNONREF//TT TRF TECHMART
:86:INV-2026-0045 PART PAYMENT
```

- `C` means money came in (a credit).
- `78500,00` is the amount.
- The text after `//` is the only clue about who paid and for what.

### UAE e-invoicing: the new piece for 2026–2027

The UAE is making e-invoicing mandatory. Instead of emailing PDFs, companies will send invoices as structured data:
- They go over a network called **Peppol**, in the UAE format **PINT AE**.
- A company doesn't connect to the network itself. It hires an **Accredited Service Provider (ASP)**, a licensed middleman.
- There are roughly 70–80 ASPs (sources disagree on the exact count), including SAP, Zoho, Tally, Avalara and Deloitte.

```mermaid
flowchart LR
  S[1. Seller<br/>our customer] --> SA[2. Seller's ASP]
  SA --> BA[3. Buyer's ASP]
  BA --> B[4. Buyer<br/>e.g. TechMart]
  SA -.copy of tax data.-> F[5. Federal Tax Authority]
  BA -.accepted / rejected.-> SA
```

This is called the **5-corner model**. The dates that matter:

| Date | What happens |
|---|---|
| **30 Oct 2026** | Companies with revenue of AED 50M or more had to pick an ASP. This deadline has passed. |
| **1 Jan 2027** | Those large companies go live. |
| **31 Mar 2027** | Mid-sized companies (under AED 50M) must pick an ASP. |
| **1 Jul 2027** | Mid-sized companies go live. This lines up with your job hunt. |
| 1 Oct 2027 | Government entities go live. |

Penalties are small:
- AED 5,000 a month for not complying.
- AED 100 per late invoice, capped at AED 5,000 a month.

> **Why this matters to us.** The network tells the seller "invoice delivered and accepted". As far as the research could find, it doesn't say "invoice paid" (still to be confirmed in the official Peppol documents). Chasing and matching the money stays manual. That gap is the opening: invoices become clean data, and we turn that data into cash.

---

## 4. The life of one invoice

Follow invoice `INV-2026-0045` from Rimalcrest Distribution (the fictional demo seller) to TechMart Electronics. The generated data first used a real company's name; phase 0.4 renamed it everywhere, including inside the PDFs.

| When | What happens | Which part of the product acts |
|---|---|---|
| **Day 0** | The invoice is created in the ERP: AED 120,000, Net 30. | The **ERP connector** copies it into our database. The sync runs on a schedule, or instantly through a webhook. |
| **Day 30** | Nothing arrives. | A nightly job checks due dates, and the invoice moves into the 0–7 day bucket. |
| **Day 33** | 3 days late. | The **dunning agent** reads the customer's history (CRM) and the invoice (ERP) and drafts a polite reminder. The draft waits in the **analyst's queue**. Nothing is sent without a human click. |
| **Day 35** | TechMart replies: "12 units arrived damaged". | The **email classifier** labels the reply as a dispute, and the **dispute agent** starts. |
| **Day 35, +40 s** | The dispute agent investigates. | It works in four steps (below). |
| **Day 36** | Approval. | The amount is above the analyst's limit, so the **controller** role must also approve. That triggers a credit note in the ERP and a reply email. |
| **Day 41** | Money arrives with a vague reference: `TT TRF TECHMART · PART PAYMENT`. | The **cash application agent** checks the open invoices, the credit note and the remittance email, and finds a 0.97-confidence match. At or above the 0.95 threshold it applies the payment automatically. Below that, the line goes to a review queue. |
| **Day 41** | Closed. | The ERP marks the invoice paid, the dashboard's DSO updates, and the audit log records who approved what, and when. |

What the dispute agent does on Day 35:
1. Extracts the facts: which invoice, how many units, what amount.
2. Finds TechMart's contract, section 7.3: damage must be reported within 7 days of delivery.
3. Finds TechMart's 5 past disputes and its parent company, Emirates Retail Holdings.
4. Writes a recommendation that cites its sources: *"Claim is outside the 7-day window. Suggest a partial credit as goodwill."*

---

## 5. How the system is wired

Read left to right:
1. Data comes in from the customer's systems.
2. It is stored and turned into events.
3. AI agents work on those events.
4. Humans approve in the web app.
5. Results are written back to the customer's systems.

```mermaid
flowchart LR
  subgraph SRC[Customer's systems]
    ERP[ERP<br/>Odoo / SAP]
    CRM[CRM<br/>Salesforce]
    MAIL[AR mailbox]
    BANK[Bank files<br/>MT940 / CSV]
    EINV[E-invoice feed<br/>via ASP]
  end
  subgraph CORE[Our platform]
    CONN[Connectors<br/>pull + webhooks]
    DB[(Postgres<br/>invoices, customers,<br/>disputes)]
    BUS{{Event backbone<br/>things that happened}}
    AG[AI agents<br/>dispute · cash · dunning · ask]
    RAG[(Knowledge<br/>contracts, past disputes)]
    LLM[LLM gateway<br/>one door to all models]
    API[API server<br/>FastAPI]
  end
  UI[Web app<br/>analyst approves]
  SRC --> CONN --> DB
  CONN --> BUS --> AG
  AG <--> RAG
  AG <--> LLM
  AG --> DB
  DB --> API --> UI
  UI -->|approve| API --> BUS
  BUS -->|write back| CONN
```

| Part | What it does |
|---|---|
| **Connectors** | Small programs that talk to each outside system's API. They translate its data into our format and handle login tokens, retries and rate limits. |
| **Event backbone** | Every important thing that happens ("email received", "payment applied") becomes an event. Several parts of the system can react to the same event without knowing about each other. |
| **Agents** | Programs that use an LLM in a loop: decide what to look up, call a tool, read the result, decide again, then produce a recommendation. |
| **LLM gateway** | The single door every AI call goes through (`src/llm/client.py`). One setting switches between OpenAI, Anthropic or our own hosted model. It also adds caching, cost tracking and safety checks in one place. |
| **Multi-tenancy** | Many client companies share one system, and none can see another's data. Every row carries a `tenant_id`, and the database itself blocks cross-tenant reads (Row-Level Security). |
| **Human in the loop** | Agents recommend; people decide. Money moves and emails go out only after an approval by the right role. That's what makes finance teams trust it. |

---

## 6. Every tool, in plain words

The April plan listed about 30 tools. The last column is the draft direction from research. **It isn't final.**

### Application

| Tool | What it is | Job in this project | Draft direction |
|---|---|---|---|
| FastAPI | Python framework for web APIs | The backend every screen and integration talks to | Keep |
| React + TypeScript | Standard way to build web app screens | Dashboard, dispute page, approval queues, chat | Keep, move to React 19 |
| GraphQL (Strawberry, Apollo) | Query language: the screen asks for exactly the fields it needs | Dashboard reads | Replace with REST + a generated TypeScript client |
| JWT, OAuth, RBAC | Login tokens, "log in with Google", role permissions | Who you are, which company you belong to, what you may approve | Keep |

### Data

| Tool | What it is | Job in this project | Draft direction |
|---|---|---|---|
| PostgreSQL | Main relational database: tables, rows, transactions | Invoices, customers, disputes, approvals, audit log | Keep. The centre of everything. |
| pgvector | Adds similarity search to Postgres | Find similar past disputes and emails | Add (replaces Qdrant) |
| Redis | Very fast in-memory key-value store | Caches, rate-limit counters, short-term memory | Keep |
| MongoDB | Document database for flexible JSON | Agent traces | Drop: Postgres JSON columns cover it |
| Neo4j | Graph database for networks of relationships | Parent and subsidiary company links | Drop: SQL handles it |
| S3 (RustFS on the laptop) | File storage in "buckets" | Contract PDFs, bank files | Keep (MinIO replaced by RustFS: ADR-022) |

### Moving work around

| Tool | What it is | Job in this project | Draft direction |
|---|---|---|---|
| Kafka | Durable, replayable log of events that many consumers can read | "Email received", "payment applied" and other events | Keep, justified as audit-grade delivery (see section 7) |
| Celery | Runs Python jobs in the background, on a schedule or a queue | Nightly syncs, sending emails | Drop: Temporal covers schedules and background jobs |
| Temporal / DBOS | Durable workflows: a process that can pause for days, survive crashes and resume exactly where it stopped | "Wait for the analyst to approve, then send, then wait 7 days, then escalate" | Add |

### AI

| Tool | What it is | Job in this project | Draft direction |
|---|---|---|---|
| LLM | Large language model (GPT, Claude, or open models like Qwen and Falcon) | Reading emails, reasoning about disputes, drafting text | Update from gpt-4o to current models |
| Agent loop | The model calls tools, reads the results, calls again, then answers | The dispute agent (3.6) | **Changed 26 Nov 2026: our own ~300-line loop, not LangGraph.** Temporal already gives durability and retries; the gateway owns every model call; one fewer dependency (ADR-026) |
| RAG | Retrieval-Augmented Generation: look up relevant documents first, then let the LLM answer using them | Pull contract clauses and past cases into the prompt | Keep |
| Embeddings | Text turned into numbers so similar meanings sit close together | Powers similarity search | Update to a multilingual model (Arabic) |
| PageIndex | Navigates a long document by its table of contents instead of by similarity | Find section 7.3 in a 15-page contract | Keep, for contracts only |
| Fine-tuning (DPO) | Further train an open model on examples of better vs worse output | Teach the right tone for reminder emails | Reframe as bilingual Arabic/English |
| vLLM | Software that serves an open model on your own GPU, fast | Run our own model instead of calling an API | Keep, as one "data stays in the UAE" option (section 7) |
| MCP | Model Context Protocol: a standard way to expose your product's tools to any AI assistant | Let Claude or ChatGPT safely query a client's receivables | Add. UAE job posts ask for it. |
| Evals | Automated tests for AI quality on a fixed set of known-answer cases | Prove the dispute agent is right X% of the time, and catch regressions | Expand. This is the core proof. |
| Guardrails | Checks on what goes into and comes out of the model | Block prompt injection hidden in customer emails; block invented numbers | Strengthen |

### Running it in production

| Tool | What it is | Job in this project | Draft direction |
|---|---|---|---|
| Docker | Packages an app and everything it needs into one portable box (an image) | Every service ships as an image | Keep |
| Docker Compose | Starts many containers together on one machine | Your laptop dev setup | Keep |
| Kubernetes | Runs containers across many machines: restarts crashed ones, scales up and down, rolls out new versions safely | Production, and installs into clients' clouds | Keep (section 7) |
| Helm + ArgoCD | Helm packages a Kubernetes app. ArgoCD keeps the cluster matching what's in Git (GitOps). | Same install everywhere | Add |
| Terraform | Infrastructure as code: describe servers, networks and databases in files, and one command builds them in the cloud | Recreate the whole cloud setup repeatably, on AWS and Azure | Add |
| CI/CD | Every code push automatically tests, builds and deploys (GitHub Actions) | Tests and evals must pass before anything ships | Keep, make it serious |
| AWS / Azure | Rented data centres: computers, databases, GPUs, networking | Production, in UAE regions | Both (section 7) |
| Prometheus, Grafana, Loki, OpenTelemetry, Langfuse | Metrics, dashboards, logs, request tracing, AI-call tracing | See what's slow, broken or expensive | Keep, trimmed |

---

## 7. The senior tools you want, and the rule that makes them count

You want Kafka, Kubernetes, Terraform, CI/CD, vLLM, AWS and Azure. Good: these separate a senior engineer from a junior.

The research found one hard rule. Interviewers ask **"why did you need this?"** about every tool.
- A tool used because the business needs it reads as judgment.
- A tool used to look good on a CV reads as padding, and they can tell within two questions.

So we keep the tools and give each one a **real business reason**. These reasons have now been checked against evidence (research round 2):

| Tool | Business reason | Verdict |
|---|---|---|
| **CI/CD with signed images, SBOMs and policy checks** | The security questionnaires that finance buyers send ask for exactly this. | **Strong** |
| **Terraform for AWS + Azure** | In March 2026, drone strikes hit 2 of the 3 AWS UAE availability zones, and AWS told customers to fail over out of the region. For data that must stay in the UAE, Azure UAE North is the only realistic backup inside the country. That makes the case for two clouds. Large clients may also want the software installed in their own cloud account ("bring your own cloud", BYOC). | **Justified** |
| **vLLM on Kubernetes GPUs** | Most clients can use managed AI that already runs inside the UAE: Core42 Compass, Azure UAE North, Oracle Abu Dhabi. Banks and government need stricter options. Claude is not available in-country. So vLLM becomes **one tier of the LLM gateway** for regulated clients, switched on only when needed and never running 24/7. | **Partial: a tier, not a requirement** |
| **Kafka + Debezium (change data capture)** | Financial events (ERP postings, bank lines) need delivery that is exactly-once and auditable. The outbox pattern plus Debezium plus Kafka is the standard way to do that. AR volume alone doesn't need Kafka, so present it as audit-grade delivery, plus one small Iceberg analytics demo for forecasting cash. | **Pattern justified; scale isn't** |

**Cost:**
- Work locally on k3d or kind for $0.
- Spin the cloud up only for demos (`terraform apply` → record → `terraform destroy`). That runs about $20–60 a month, covered by startup credits.
- Leaving one GPU node plus EKS running costs about $750 a month. **Never leave it running.**

---

## 8. Where we are now

| Status | Area | Detail |
|---|---|---|
| Done | Planning | System design, 66-phase build plan, tool list, folder structure. All April 2026, now being reworked. |
| Done | Demo data | 33 files in `corpus/`: 10 contracts, 3 policies, 100 invoices, 50 emails, 25 past disputes, 7 bank files, eval sets, 300 tone examples. |
| Not started | Code | No application code yet. `src/` and `frontend/` don't exist. We are at phase zero. |
| Needs fixing | Data issues | Dates frozen at April 2026. A real company name is used for the demo seller. `master_data.json` is missing. Some eval numbers were typed by hand. |

**Next:** research and planning are done. The concept is in `docs/CONCEPT.md`, the decisions in `docs/DECISIONS.md`, and the plan in `docs/BUILD_PLAN.md`. Building starts at phase 0.1, and `progress.md` always shows the current position.

---

## 9. Glossary

### Finance
| Term | Meaning |
|---|---|
| AR (Accounts Receivable) | Money customers owe you, and the team that collects it |
| AP (Accounts Payable) | Money you owe suppliers. The mirror image of AR. |
| Invoice-to-Cash | The whole process from sending a bill to the money landing and being recorded |
| DSO | Days Sales Outstanding: average days from sale to cash |
| Aging | Days past due, grouped into buckets |
| Dunning | Escalating payment reminders |
| Dispute | A customer's objection to paying all or part of an invoice |
| Credit note | Official document that reduces what a customer owes |
| Cash application | Matching incoming payments to the right invoices |
| Remittance advice | Customer message listing which invoices a payment covers |
| MSA | Master Service Agreement, the main contract with a customer |
| Controller | Senior finance person who approves large decisions |
| CFO | Chief Financial Officer, usually the buyer of our product |

### Systems, formats and UAE rules
| Term | Meaning |
|---|---|
| ERP | Accounting and operations system: Odoo, SAP, Dynamics, Zoho, Tally |
| CRM | Customer and sales system: Salesforce, HubSpot, Zoho CRM |
| MT940 | Old text format for bank statements (SWIFT) |
| camt.053 | Newer XML (ISO 20022) bank statement format |
| SFTP | Secure file transfer; how banks often deliver statement files |
| E-invoicing | Sending invoices as structured data through an official network instead of as PDFs |
| Peppol | The international network for exchanging e-invoices |
| PINT AE | The UAE's version of the Peppol invoice format |
| ASP | Accredited Service Provider: a licensed company that connects a business to the e-invoicing network |
| FTA | Federal Tax Authority; the 5th corner, which receives tax data |
| 5-corner model | Seller, seller's ASP, buyer's ASP, buyer, plus the tax authority |
| Data residency | A rule that data must be stored or processed inside a given country |
| PDPL | UAE Personal Data Protection Law |
| CBUAE | Central Bank of the UAE; its outsourcing rules bind banks |
| Free zone | Business area with its own rules and licences, like DIFC, ADGM, Hub71 or Dubai Internet City |

### Software architecture
| Term | Meaning |
|---|---|
| Multi-tenant | One system serving many client companies, with their data kept apart |
| Tenant | One client company inside a multi-tenant system |
| RLS | Row-Level Security: the database itself refuses to show rows from another tenant |
| JWT | A signed login token the browser sends with each request |
| RBAC | Role-based access control: analyst, controller, admin, viewer |
| API | A way for programs to talk to each other over the network |
| Webhook | An outside system calling our API the moment something happens |
| REST | The common style of web API: URLs plus GET, POST and so on |
| GraphQL | API style where the client asks for exactly the fields it wants |
| Event | A record that something happened, like "payment applied" |
| Kafka | Durable, replayable event log that many services can read |
| CDC | Change Data Capture: turns every database change into an event (Debezium is the common tool) |
| Outbox pattern | Write the event in the same database transaction as the data change, so the two can never disagree |
| Queue | A to-do list of jobs that workers pick up |
| Celery | Python background job runner |
| Durable execution | Workflows that survive crashes and can wait days for a human (Temporal, DBOS) |
| Lakehouse | Cheap file storage plus table formats like Apache Iceberg, for analytics on large data |
| Circuit breaker | Stops calling a failing service for a while instead of piling on more requests |
| Rate limiting | Caps how many requests someone can make per minute |
| Cache | Keeping a recent answer so you don't compute or fetch it again |

### AI
| Term | Meaning |
|---|---|
| LLM | Large language model |
| Agent | An LLM that loops: plan, call a tool, read the result, repeat, answer |
| Tool calling | The LLM asking our code to run a function, like "look up invoice" |
| RAG | Retrieve relevant documents first, then let the LLM answer using them |
| Embedding | Text turned into a list of numbers so similar meanings are close together |
| Vector database | Stores embeddings and finds the nearest ones fast (pgvector, Qdrant) |
| Prompt injection | Hidden instructions in input (like a customer email) that try to hijack the AI |
| Guardrails | Checks around the model's inputs and outputs |
| Evals | Automated tests that measure AI quality on known cases |
| LLM-as-judge | Using a model to grade outputs, with its grades checked against human grades |
| Golden set | Hand-checked test cases with known right answers |
| Fine-tuning | Further training an existing model on your own examples |
| DPO | Direct Preference Optimization: fine-tuning from pairs of "better" and "worse" answers |
| LoRA | A small add-on file that fine-tunes a big model cheaply |
| Open-weight model | A model you can download and run yourself: Qwen, Falcon, Llama, Mistral |
| vLLM | Fast server for running open models on GPUs |
| GPU | The chip that runs AI models fast. Expensive to rent. |
| MCP | Model Context Protocol: a standard for exposing tools to AI assistants |

### Infrastructure and operations
| Term | Meaning |
|---|---|
| Container | A packaged app that runs the same everywhere |
| Docker image | The packaged file a container is started from |
| Docker Compose | Starts several containers together on one machine |
| Kubernetes (K8s) | Runs and heals containers across many machines |
| Pod | The smallest unit Kubernetes runs: one or more containers |
| Helm chart | A packaged, configurable Kubernetes install for an app |
| GitOps / ArgoCD | The cluster automatically matches what's in a Git repo |
| EKS / AKS | Managed Kubernetes on AWS / Azure |
| ECS Fargate | AWS service that runs containers without managing servers or Kubernetes |
| k3d / kind | Small Kubernetes clusters that run on your laptop inside Docker |
| Terraform | Describe cloud infrastructure in code and create it with one command |
| IaC | Infrastructure as Code |
| CI/CD | Continuous Integration / Delivery: automatically test, build and deploy on every push |
| OIDC (in CI) | CI logs into the cloud with short-lived tokens instead of stored passwords |
| SBOM | Software Bill of Materials: a list of everything inside an image |
| Image signing (cosign) | Cryptographic proof that an image came from your pipeline |
| VPC | Your private network inside a cloud |
| BYOC | Bring Your Own Cloud: the software installs into the client's cloud account |
| Region | A cloud provider's data centres in one place, like AWS me-central-1 (UAE) or Azure UAE North |
| Availability zone | One separate data centre inside a region; a region has several |
| DR | Disaster Recovery: keeping a backup site to fail over to |
| Observability | Metrics, logs and traces that show what a system is doing |
| Trace | The full path of one request through every service, with timings |
| FDE | Forward Deployed Engineer: builds and ships the product inside a client's real environment |
