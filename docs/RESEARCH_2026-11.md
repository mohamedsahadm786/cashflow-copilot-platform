# Research — November 2026 relaunch

Compiled 1 Nov 2026 from 8 web-research agents in two rounds.

Labels on claims:
- **[V]** verified against a primary source or several sources
- **[S]** single or secondary source
- **[I]** inference

Known gaps:
- X/Twitter search mostly failed in round 1. Discourse comes from Hacker News, company blogs and talks.
- Salary figures are mostly blog estimates.
- Prices for models other than Anthropic's come from aggregators.

---

## Round 1

### A. UAE job market for FDE / AI / cloud roles

**Who is hiring**

| Company | Role | Date | Source |
|---|---|---|---|
| OpenAI | "Forward Deployed Engineer – UAE", Abu Dhabi. Hybrid, up to 50% travel. Senior. | Sep 2026 | https://openai.com/careers/forward-deployed-engineer-uae-abu-dhabi-uae/ |
| OpenAI | AI Success Engineer, Abu Dhabi | May 2026 | https://misujob.com/jobs-public/ai-success-engineer-abu-dhabi-uae-1766694/ |
| Northslope (ex-Palantir founders) | Office in ADGM with a founding FDE team; raised $22M | Jun 2026 | [V] https://www.businesswire.com/news/home/20260618994746/en/ |
| Careem | Founding FDE – Enterprise Agentic AI | Apr 2026 | https://builtin.com/job/founding-forward-deployed-engineer-workos-enterprise-agentic-ai/9004255 |
| Careem | Staff Backend Engineer (AI Platform); Senior SWE II (agent observability) | Apr 2026 | https://www.serendipath.com/jobs/staff-software-engineer-backend-ai-platform-apply-at-careem-5406 |
| Talabat | Senior SWE, AI Platform | 2026 | https://www.mncjobsgulf.com/jobs/senior-software-engineer-ii-ai-platform-dubai-2073308 |
| G42 / Presight | Engineer – AI, Senior Engineer – AI (agentic, RAG). Postings repeat. | 2026 | https://jobs.g42.ai/Presight/job/Abu-Dhabi-Engineer-Artificial-Intelligence-Abu/732518622 |
| Deeplight | Applied AI Engineer – Agentic Systems (MCP, Docker, AWS/Azure) | Oct 2026 | https://jobxdubai.com/jobs/ab95536a-applied-ai-engineer-agentic-systems.md |
| AWA / Halian | AI Engineer contract: LangGraph + MCP for banking documents, AED 25–28.5k/month | 2026 | https://www.halian.com/jobs/ai-engineer-239784 |
| PwC ME, Big4 "FDE Units" | AI architect, AI strategist | 2026 | https://zerotaxjobs.com/jobs/ai-architect-fde-unit-24b1wp55 |
| Cohere (Dubai), Cognizant (Dubai), Beam AI | FDE roles | Sep 2026 | https://ae.indeed.com/q-forward-deployed-engineer-l-dubai-jobs.html |

- **Anthropic:** no UAE office. Its UAE link is capital only (MGX in the Series G and H) [V].
- **G42:** has begun "hiring" AI agents into roles with probation periods [V] (https://gulfnews.com/business/markets/g42-opens-jobs-to-ai-agents-who-must-qualify-and-clear-probation-1.500457089).

**What the posts ask for**
- **UAE AI postings:** Python and FastAPI, LangGraph / LangChain / CrewAI, **MCP servers**, RAG plus vector databases, guardrails, evals, Docker, AWS or Azure.
- **Global FDE posts** (about 1,000 posts, H1 2026), from a vendor source [S] (https://getperspective.ai/blog/2026-fde-hiring-trends-what-1000-job-posts-reveal):
  - 95%+ ask for Python/TS, SQL, a cloud provider, and Docker/Kubernetes.
  - 80%+ ask for LLM apps, RAG and evals.
  - 70%+ ask for customer discovery, and that share is rising.
- **Cloud split** [I]: Azure dominates government, banks and the G42 world (sovereign cloud, UAE North/Central). AWS is common at startups (me-central-1). Oracle OCI Abu Dhabi is growing.
- **Kubernetes and Terraform** appear in nearly every cloud or FDE-infrastructure post. Some FDE infrastructure roles are entirely about private-cloud and on-prem rollouts.
- **Arabic** is rarely required for engineering roles. It's a plus for government-facing FDE work.

**Salaries (AED per month, tax-free, mostly estimates)**

| Role | Junior | Mid |
|---|---|---|
| AI / GenAI Engineer | 15–25k | 25–40k |
| FDE at a local delivery firm | 12–20k | — |
| Agentic contract | — | 25–28.5k |
| Cloud Engineer | 7–13k | — |

Realistic target for you: **AED 15–22k**, or 25k+ at startups or on contracts with agentic and MCP skills [I].

**Visa and Emiratisation**
- Mainland firms with 50+ staff must have 10% Emiratis by 31 Dec 2026 [V] (https://www.agbi.com/employment/2026/06/tougher-rules-for-uae-firms-as-emiratisation-deadline-hits/).
- **Free-zone firms (ADGM, DIFC, Hub71, DIC) are mostly exempt.** They're the most open to non-nationals.

**2027 signals**
- Abu Dhabi is spending AED 13bn to become an "AI-native government by 2027" [V] (https://www.mediaoffice.abudhabi/en/technology/abu-dhabi-government-digital-strategy-2025-2027-accelerates-ai-native-government-journey/).
- The federal budget for 2027–29 is AED 292.5bn, with an AI focus [V].
- A hiring rebound is expected in 2027; AI/ML, cloud and DevOps roles are the hardest to fill [V] (Gulf News, 8 Jul 2026).

### B. UAE AR / e-invoicing market

**E-invoicing timeline** [V] (MD 243/244 of 2025, amended by MD 66/2026)

| Who | Appoint an ASP by | Go live |
|---|---|---|
| Firms with revenue ≥ AED 50M | 30 Oct 2026 (moved from 31 Jul) | 1 Jan 2027 |
| Firms under AED 50M | 31 Mar 2027 | 1 Jul 2027 |
| Government | 31 Mar 2027 | 1 Oct 2027 |

- **Format:** Peppol PINT AE in a 5-corner model. Corner 5 is the Federal Tax Authority (FTA).
- **Penalties** (Cabinet Decision 106/2025) are small: AED 5,000 a month for not complying, and AED 100 per late invoice, capped at AED 5,000 a month [V].
- **ASP count:** sources conflict. The MoF page said 83, other sources say 69 or 79. Treat it as about 70–80 [S].
- **"No payment-status message in PINT AE"** is unconfirmed. One vendor says "status feedback where applicable" [S]. **Check docs.peppol.eu before building the pitch on this.**

**Other drivers**
- **No UAE late-payment law.** Interest is contractual, capped at 12% where none is agreed [S].
- **Open Finance (AlTareq / Nebras) is live.** Reading bank accounts needs a CBUAE licence, or a partner such as Lean or Pay10 [V/S].
- **Aani** instant payments has Request-to-Pay but a cap of AED 50k per transfer [V].
- **Bank files** are a mix of MT940, CSV and PDF [I].

**ERPs to support, in priority order** [S/I]: SAP Business One, then Dynamics 365 BC, then Odoo, then Zoho Books, then Tally. Salesforce + Odoo is an uncommon combination in the UAE mid-market.

**Competitors**
- **Global AR vendors** (HighRadius, Esker, Upflow, Growfin, Chaser, Kolleno and others): no UAE presence found [S].
- **Sidetrade** serves Accor in the Middle East from its global HQ [S].

| Regional player | What they do | Funding |
|---|---|---|
| ClearGrid | Consumer collections | $10M |
| Alaan | Spend management, AP | $48M, Series A |
| Wio Business | Business bank account with invoicing | — |
| omnispay | SME collections | $2M |
| Comfi | Invoice finance | $65M, pre-Series A, Apr 2026 [V] |

- **Agentic AR elsewhere:** Stuut ($52.5M Series B, Oct 2026), Fazeshift ($22M), Cleavr, Paraglide, Daylit, Genpact, and SAP's Joule cash agent.
- **AI agent features are becoming a commodity everywhere. The defensible part is what's specific to the UAE** [I].

**Pain data**
- Atradius: 58% of UAE B2B credit sales were paid late in 2025; about 2 in 5 invoices in Aug 2026 [V].
- PwC: Middle East DSO about 81 days; $54.7B of cash trapped [S/V].

**Go-to-market**
- **Licences:** DIFC AI licence about $1.5k a year; Hub71 Access programme up to AED 750k [S/V].
- **Sales cycle:** expect 4–9 months [I].
- **Mid-market budget:** goes to e-invoicing projects in Q1–Q2 2027 [I].

**Wedges**
1. A post-ASP cash layer, sold through ASPs as a channel.
2. Cash application for messy UAE bank data.
3. Arabic/English dispute and dunning agents.

**Risks**
1. Platforms bundle it in (Zoho, Tally, SAP, Alaan, Wio).
2. Weak buying urgency and slow sales cycles.
3. A heavy integration and trust burden for one person.

### C. 2026 AI engineering stack (keep / replace / drop)

| Old plan | Verdict | Why / source |
|---|---|---|
| LangGraph | Keep | 1.0 has been stable since Oct 2025 [V] |
| Celery + Kafka for agent workflows | Replace with durable execution (Temporal or DBOS) | Workflows that pause for days and wait for a human. Temporal's OpenAI Agents SDK integration is GA (Mar 2026) [V] |
| MCP (was Phase 66, optional) | **Add as core** | The 2026-07-28 spec is stateless, with OAuth hardening (RFC 9728/8707) [V]. More than 30 CVEs in early 2026, so gate every tool [S] |
| gpt-4o / 4o-mini | Replace | Anthropic: Haiku 5.5 $0.10/$0.50, Sonnet 5.5 $2/$10, Opus 5.5 $4/$20 [V]. OpenAI GPT-6.x tiers [S] |
| DPO on Llama 3.1 8B | Reframe | Llama 3.1 is stale. Fine-tune Qwen or Falcon-H1 Arabic for bilingual dunning, then compare it honestly against a frontier model, with cost per 1,000 emails |
| Qdrant | Replace with pgvector | One tenancy model; fine below 10M vectors [S] |
| Neo4j GraphRAG | Drop | AR relationships are relational [S/I] |
| PageIndex | Keep, MSAs only | |
| BGE embeddings | Replace with Qwen3-Embedding or BGE-M3 (multilingual) | |
| LlamaIndex, GPTCache, MongoDB | Drop | |
| Ragas | Keep, and add promptfoo (red-teaming), DeepEval, a golden set of 200–500 cases, judges checked against human labels (kappa), online evals | |
| Guardrails AI as the defence | Replace with an architectural defence | OWASP Agentic Top 10 (Dec 2025): ASI01 is goal hijack. Use a quarantined, tool-less extractor (the dual-LLM / CaMeL idea), recipient allowlists, human approval on every send and payment, and an append-only audit log |
| K3s on one EC2 | Replace | It reads as a toy. Use Terraform with ECS Fargate or EKS+ArgoCD, RDS, OIDC CI, per-tenant cost tags |
| GraphQL + Apollo, React 18 | Replace | OpenAPI → generated TS client → TanStack Query, React 19 |
| Langfuse + Prometheus/Grafana/Loki/Jaeger | Keep, trimmed | Add OTel GenAI semantic conventions. Consider Tempo instead of Jaeger |

### D. FDE hiring signals

Sources: Sierra's blog, First Round Review, Decagon's AI Engineer World's Fair talk, Latent Space, Hacker News.

**How interviews work**
- **Sierra** replaced algorithm rounds with Plan → Build (2 hours, any AI tools) → Review (demo, code review, path to production). It scores "scoping, data model, judgment, product thinking" [V] (https://sierra.ai/blog/the-ai-native-interview).
- **Palantir** uses decomposition questions like "No one has ever been able to solve this problem. How would you solve it?" [V] (https://review.firstround.com/so-you-want-to-hire-a-forward-deployed-engineer/).

**What the companies value**
- **Decagon:** "**restraint** is the scarce skill" [V].
- **First Round:** pedigree can be an anti-signal, and dogmatism is a red flag [V].
- **Anthropic:** accepts a "technical founder" background for FDE roles [V].
- **OpenAI** (Colin Jarvis): "Start with the outcome, do what it takes, then follow with scale" [V].
- **Hacker News:** what's scarce is people who are strong engineers and also have customer instincts [V].

**The 10 things a 2027 flagship project should show, ranked**
1. A real pilot user with a measured outcome, written up as a case study.
2. An eval harness: a golden set, failure categories from reading traces, a calibrated judge, and CI that fails on regressions.
3. A written discovery and decomposition of the problem.
4. Real systems of record and messy data.
5. A deployed path to production: auth, monitoring, rollback, cost per task.
6. Restraint, backed by a decision log.
7. Human-in-the-loop design: confidence thresholds and review queues.
8. Cost and latency reported alongside quality.
9. Visibly fast building with AI tools.
10. Domain depth, plus a write-up a non-technical buyer can follow.

---

## Round 2

### E. Alternative concepts, compared

| # | Concept | Hiring | Sells | Buildable | Tech fit | Total |
|---|---|---|---|---|---|---|
| 1 | **AR cash layer on e-invoicing** | 5 | 4 | 4 | 4 | **17** |
| 2 | Sovereign in-country LLM / agent gateway (banks, government) | 5 | 2 | 4 | 5 | 16 |
| 3 | Healthcare claims-denial agent (DHA eClaimLink / DoH Shafafiya) | 4 | 4 | 2 | 5 | 15 |
| 4 | AML/KYC copilot for DNFBPs (brokers, gold dealers; goAML) | 4 | 3 | 3 | 3 | 13 |
| 5 | Customs / trade-document AI (Jebel Ali) | 3 | 3 | 3 | 3 | 12 |

**Rejected early**
- **Corporate tax:** flat penalties, and accountants own the work.
- **PDPL:** the executive regulations still aren't out, so there's no deadline to sell against.
- **Emiratisation / WPS:** the government already does the verification, and the fix is hiring, not software.

**Backtests**
- **#1 wins** on hard dates and measured pain. It's demoable end to end, and UAE FDE roles match it.
  - Risk: ASPs move into AR themselves (Cygnet, Hubpay, Comfi).
  - The route to market is a partnership with an ASP or ERP vendor.
- **#2 is the skill set UAE FDE roles are built around, but it isn't sellable by one person.** Banks and government buy from G42, Microsoft and OpenAI. **Use it as the deployment layer of #1.**
- **#3** has a real data-residency requirement (Federal Law 2/2019 on health data). It needs ICD/CPT/DRG coding expertise, there's no public sandbox, and Klaim and Santechture are already there. Better as a later job target.
- **#4:** buyers are small and would rather pay consultants. Dubai RegTech funding is tiny ($2.5M across 5 funded companies).
- **#5:** crowded (Digicust, Beam, Turbolens), and the core is document extraction with no need for heavy infrastructure.

**Recommended framing:** *"E-invoicing-native receivables + cash application, deployable into your own AWS or Azure UAE tenancy."*

Context: UAE startup funding was $1.6B in the first 9 months of 2026. There are fewer deals but bigger ones, so a demo needs real integrations, not just a chat UI.

### F. Backtest: does the business *need* heavy infrastructure?

**(a) Self-hosted vLLM because of data residency: WEAK, keep it as one tier**

In-country managed options exist:

| Option | Status inside the UAE | Source |
|---|---|---|
| Azure OpenAI, UAE North | Regional / Regional Provisioned keep data in-region. The model list includes gpt-5.1 and gpt-6-sol. Provisioned is expensive (gpt-6-sol needs 50+ PTU). | [S] https://learn.microsoft.com/en-us/answers/questions/6048261/ |
| Core42 Compass | 50+ models hosted in the UAE | [S] https://www.core42.ai/compass/documentation/compass-overview |
| OCI Generative AI, UAE Central (Abu Dhabi) | Live since 5 May 2026 | [V] https://docs.oracle.com/iaas/releasenotes/generative-ai/abu-dhabi-region.htm |
| OpenAI | Data residency at rest in the UAE; inference not confirmed in-country | [S] |
| AWS Bedrock me-central-1 | Claude runs as **Global cross-region inference only**, not in-region | [V] |
| Anthropic API | `inference_geo` offers only us or global | [V] |

What the rules actually require:
- **PDPL** allows cross-border transfers with safeguards.
- **The CBUAE outsourcing rules** bind *banks*, not corporate AR teams [V/I].
- **E-invoice data:** the in-UAE storage requirement was reportedly dropped [S, conflicting].
- **Government, health and critical infrastructure** are stricter.

**Reframe:** an LLM gateway with **residency tiers**:
- Default: frontier APIs.
- UAE-resident tenants: Compass, Azure Regional or OCI.
- Regulated tenants: self-hosted vLLM, scaled to zero when idle.

**(b) BYOC on AWS + Azure: WEAK now, STRONG with enterprise buyers**
- **It's an established pattern.** ClickHouse, Zilliz and Cohere all run it. Langfuse publishes `langfuse-terraform-aws` and `-azure` modules plus a Helm chart, which is the shape to copy [V].
- **The strongest argument is real:** in **March 2026, drone strikes hit 2 of 3 AWS me-central-1 availability zones, and AWS told customers to fail over out of the region** [V] (https://www.theregister.com/2026/03/02/amazon_outages_middle_east/). Azure UAE North is the only DR target inside the country.
- **Reframe:** one Helm umbrella chart, a full AWS Terraform module plus a minimal Azure one, and ArgoCD. Pitch it as **"UAE-resident deployment with cross-cloud DR."**

**(c) Kafka + Debezium outbox + Iceberg: the pattern is credible, AR volume doesn't need it**
- Confluent Tableflow (Kafka → Iceberg) is GA [V]. Debezium + Iceberg is mainstream.
- AR volume is thousands of events a day, so Postgres alone could handle it [I].
- **What is justified:** a transactional outbox for audit-grade, exactly-once delivery of financial postings.
- **Reframe:** an outbox → Debezium → Kafka (Strimzi). Add a thin Iceberg demo (one CDC table to Iceberg on MinIO, queried with DuckDB or Trino) for aging and DSO forecasting.

**(d) CI/CD with OIDC, cosign, SBOM, Kyverno/OPA, and `terraform plan` on PRs: STRONG**

This maps directly to the SOC 2 and security questionnaires that finance buyers send.

**GPUs**
- me-central-1 has G5, G6 (L4), G6e and P5en [V].
- Azure UAE North has ND H100 v5 and NCads H100 v5, but GPU quota starts at 0 [S].
- A 24/7 L4 running an 8B model at 4-bit costs about $650–750 a month, plus about $73 for EKS. On-demand with scale-to-zero (Karpenter/KEDA) for about 20 demo hours costs about **$20–40 a month** [I].

**vLLM on Kubernetes**
- Use vLLM production-stack (Helm) or KServe LLMInferenceService (built on llm-d).
- llm-d disaggregation and NVIDIA Dynamo are padding at this scale [S/I].

**Recommended justified heavy stack**
1. LLM gateway with residency tiers.
2. vLLM production-stack on a scale-to-zero GPU pool.
3. A Helm umbrella chart, ArgoCD, and Terraform: a full AWS me-central-1 module and a minimal Azure UAE North DR/BYOC module.
4. Postgres outbox → Debezium → Kafka (Strimzi), plus one Iceberg sink for forecasting.
5. GitHub Actions with OIDC, cosign, an SBOM, Kyverno, and `terraform plan` on PRs.

**Cost plan**
- AWS Activate and Microsoft for Startups each give about $1–5k in credits [S].
- Daily work costs $0: k3d or kind plus LocalStack on the laptop, one profile at a time.
- Cloud demos: `terraform apply` → record → `terraform destroy`, with budget alerts at $25 and $50. Expect **about $20–60 a month**.

### G. Skill frequency in 75 real UAE job posts (2026, ~80% posted Aug–Oct)

**Sample:**
- FDE: 12 posts
- AI/ML/GenAI: 20 posts
- Cloud/DevOps: 15 posts
- Data: 14 posts
- Backend (AI products): 14 posts

**Reliability:**
- Small samples, so every percentage is roughly **±15 points**.
- The sample leans toward consultancies, AI startups and Abu Dhabi AI firms. Big names (Careem, ENBD, FAB, ADNOC) are under-represented because their posts were gated.
- Most posts came via freehire.me (a LinkedIn/Ashby mirror). Reddit and X gave nothing useful.

| Tech | FDE | AI/GenAI | Cloud/DevOps | Data | Backend-AI | All |
|---|---|---|---|---|---|---|
| Python | **92%** | **80%** | 47% | 64% | 50% | 67% |
| CI/CD | 50% | **70%** | **87%** | 36% | 36% | 57% |
| Kubernetes | 17% | 50% | **100%** | 21% | 14% | 43% |
| Docker | 17% | 50% | 60% | 21% | 43% | 40% |
| Azure | 25% | **55%** | 53% | 36% | 21% | 40% |
| AWS | 42% | 40% | 33% | **57%** | 21% | 39% |
| Security/compliance (PDPL, CBUAE, residency) | 8% | 30% | **67%** | 36% | 43% | 37% |
| SQL/Postgres | 8% | 30% | 7% | **71%** | 43% | 32% |
| Observability | 33% | 20% | 53% | 21% | 21% | 29% |
| RAG / vector DB | 25% | **55%** | 0% | 21% | 14% | 25% |
| TypeScript/Node | **67%** | 10% | 0% | 0% | 64% | 25% |
| Terraform/IaC | 8% | 5% | **80%** | 29% | 0% | 24% |
| LangGraph/LangChain | 25% | **55%** | 0% | 7% | 0% | 20% |
| Spark/Databricks | 8% | 30% | 0% | **57%** | 0% | 20% |
| GCP | 25% | 20% | 27% | 21% | 7% | 20% |
| Evals/LLMOps | 8% | **40%** | 0% | 7% | 0% | 13% |
| Go | 17% | 0% | 7% | 0% | **50%** | 13% |
| Java/C# | 50% | 5% | 7% | 0% | 14% | 13% |
| Kafka | 0% | 10% | 0% | 36% | 7% | 11% |
| Airflow | 0% | 5% | 0% | 43% | 0% | 9% |
| MCP | 17% | 25% | 0% | 0% | 0% | 9% |
| Helm | 8% | 0% | 33% | 0% | 0% | 8% |
| Azure OpenAI | 0% | 25% | 0% | 0% | 7% | 8% |
| ArgoCD/GitOps | 0% | 0% | 33% | 0% | 0% | 7% |
| vLLM / self-hosted serving | 0% | 20% | 0% | 0% | 7% | 7% |
| Snowflake / dbt | 0% | 5% | 0% | 21% | 0% | 5% |
| Arabic (always "a plus") | 17% | 0% | 7% | 0% | 0% | 4% |
| OCI | 0% | 0% | 0% | 0% | 0% | 0% |

**Table stakes**

| Who | What's expected |
|---|---|
| Everyone | Python, plus CI/CD |
| FDE | TypeScript, and shipping LLM features to clients. Real FDE posts are senior (5–8+ years at OpenAI, Salesforce, Cognizant). |
| AI | RAG, LangGraph, Docker/Kubernetes, and one cloud (usually Azure) |
| DevOps | Kubernetes, Terraform, CI/CD, DevSecOps, Prometheus/Grafana |
| Data | SQL, Spark/Databricks, Airflow |
| Backend | Go or TypeScript, plus Postgres |

**Differentiators** (rare overall, but common in Lead and Senior posts):
- **Evals/LLMOps**: Langfuse, LangSmith, promptfoo.
- **MCP**: new in 2026. Seen at Cognizant, Al-Futtaim, Arada, Datavent and others.
- **Self-hosted or sovereign LLM serving**: vLLM, TGI, air-gapped setups. Seen at Deeplight, TII, AI71, Datavent and Aleroy.
- **GitOps and Helm**: in senior DevOps posts.
- **Kafka**: mainly in Data posts.
- **Explicit UAE compliance**: PDPL, CBUAE, data residency.

**AWS vs Azure: effectively tied (30 posts vs 29).**
- Government, sovereign and Abu Dhabi AI firms (G42, Presight, Core42, Deeplight, Dubai Holding) lean Azure.
- Startups and consumer tech lean AWS.
- Consultancies say "AWS or Azure".
- GCP appears in 20% of posts, almost never as the only cloud. OCI appears in none.
- → **Building for both clouds is justified by the market itself.**

**Certifications:**
- Only 10 of 75 posts name one, and it's always "preferred", never required.
- Most useful for AI roles: **AI-102 / AI-103 (Azure AI)**.
- Databricks GenAI or Data Engineer Associate helps for data roles.
- CKA and Terraform Associate matter only for DevOps.
- No UAE post named AWS SAA.
- **A deployed project outweighs any certification.**

**Takeaway for the flagship project:**
- Python/FastAPI with LangGraph RAG agents covers the table stakes.
- The senior signal comes from:
  - an eval harness with Langfuse
  - an MCP server
  - AKS/EKS + Terraform + GitHub Actions
  - a documented data-residency/PDPL design with a vLLM option
- The main gaps are Terraform and a managed cloud deploy.

**Posts sampled (selection; full list of 75 with links in the agent's crawl):**
- **FDE:** OpenAI UAE, Telnyx, Sia Partners, Cognizant, Amdaris, Cohere, SPsoft, InDebted, Salesforce, Gecko Robotics, Palantir, Anson Construction.
- **AI:** Al-Futtaim/Orient, Dicetek, Arada, NAFFCO, Luxoft, Datavent, Deeplight, TII, AI71, Careem, Nagarro, Amana, Twelve Data, Discovered MENA (junior).
- **DevOps:** Emirates Group SRE, Presight SRE, Deeplight, Halian, QuantumGate, InvestSky.
- **Data:** G42, CNTXT, Luxoft Databricks, Venquis, Salt (bank), Al Tayer, Washmen.
- **Backend:** Dizzaract and Aleroy (LLM inference), FitNext (fintech AI payments), Talabat, Deeplight.

### H. Reddit + HN on projects that get people hired vs. "resume padding"

**Method.**
- **What worked:** Reddit through the Arctic Shift archive API, and Hacker News through the hn.algolia API. Every quote below was read in full [V].
- **What didn't:** X/Twitter, LinkedIn and Blind. Those sites blocked the crawler.

**What made people say "hire"**
- "I hired a guy off a side project… as a journalist he'd built a bunch of scrapers to do his job for him." It was a real tool for a real job. *(r/ExperiencedDevs, Feb 2026)*
- Side projects fail when they lack "any sort of external validation or business purpose". They work when "built in coordination with a domain expert". *(same thread)*
- From a former hiring manager: if you can explain "what it is that you did (and why you made the choices you did), then that is a huge GREEN FLAG". *(r/devops, Feb 2026)*
- A side project mostly helps when it fills "a gap in paid work experience in a required tech stack". *(r/ExperiencedDevs, May 2026)*
- From a self-hosted LLM contractor: "live product — status page at /status is the résumé." *(HN, Jul 2026)*

**When Kubernetes/Kafka projects hurt**
- "If you're applying for a Sr position… bragging about running K8s… we use ECS." *(r/devops)*
- Side projects have "no stakeholders pushing back, no legacy code". One commenter has seen candidates with beautiful architecture "completely stall" on "the schema is wrong and we can't migrate for 6 months".
- "Resume Driven Development" is a common HN complaint about Kubernetes and Kafka. Another would rather hire domain knowledge than "the intersection of Kubernetes, FastAPI, Kafka and some AWS Branded tech". *(HN, Sep 2026)*
- A war story upvoted 299 times: a company "using Kafka as a Postgres database… This company no longer exists." *(r/dataengineering, Sep 2026)*
- **Never pass off a side project as work experience.** Interviewers probe to catch exactly that. The well-received alternative: "build it, document it and the potential impact".

**What impresses, by role**

| Role | What impresses |
|---|---|
| DevOps | Certifications act as filters. CKA is valued more than Terraform Associate. Repos get criticised for having no diagram and no monitoring. |
| Data | A realistic end-to-end project with orchestration, logging, BI and good data modelling, built on self-sourced data rather than Kaggle. |
| AI | "Typical off-the-shelf dataset project… I don't even bother opening it." People who own eval harnesses get hired. "90% of AI agent projects… don't need agents." Expect "what happens when the AI gets it wrong?" |
| FDE | Talk to each level (the developer's effort, the business person's timeline and cost, the CISO's risk). "Work through the painful integrations." |

**Gulf reality (2026)**
- r/UAE, Oct 2026: 200+ applications led to 2 interviews. "Applying over websites… era is over". "It's all about your network and referrals."
- **Tactics that worked:**
  - Write "Open to relocate / available in X weeks" at the top of the CV.
  - Set your LinkedIn location to Dubai.
  - Message recruiters directly.
  - Check the careers pages of non-tech companies every day. One person got AED 16k at a bank this way.
- **Communities:** AI Salon Dubai (DIFC), dubai.aitinkerers.org, 24six9.
- No Gulf thread credited a portfolio project with landing an offer. The network is the multiplier.

**Build in public:** no verified "posted my project → hired" stories for 2025–26. One person broke into Kafka work "by writing articles for blogs and a chapter in a book". AI-generated content is eroding the value of posting as a signal.

**How to make heavy infrastructure read as judgement rather than padding** (adopted in `docs/DECISIONS.md`)
1. Lead with the problem, constraints and numbers.
2. Write one ADR per heavy component, including what would make you remove it.
3. Keep a simple profile that runs without Kafka, Kubernetes or vLLM.
4. Keep a failure-mode table, and run a real chaos drill written up as an incident note.
5. Put cost per profile in plain numbers, including the vLLM vs API break-even.
6. Lead with evals.
7. Get external validation from a domain expert.
8. Make it skimmable: a diagram, a 3-minute video, a live status page.
9. Never present it as employment.
10. For FDE roles, frame it as a customer engagement: discovery doc, runbook, rollout, the CFO summary.

**10 interview questions this project will attract** (answers go in `docs/INTERVIEW_PREP.md` as phases complete)
1. Why Kafka? What breaks with a Postgres outbox alone, and at what volume do you need Kafka?
2. A poison message arrives at 2am. Walk through idempotency, retries and the dead-letter queue (DLQ).
3. Why Kubernetes instead of ECS or Compose? What did it cost you in operations?
4. What is the cost per tenant per month? Where is the vLLM vs API break-even?
5. How do you know the dispute agent is right? Show the eval set and a regression you caught.
6. How is tenant isolation enforced? What happens if the middleware is bypassed?
7. What are your recovery point and recovery time objectives (RPO/RTO)? Have you actually restored a backup?
8. The schema is wrong and you can't migrate for 6 months. What do you do?
9. What would you delete to ship in two weeks?
10. Which parts did AI write? Explain the trickiest one without looking.
