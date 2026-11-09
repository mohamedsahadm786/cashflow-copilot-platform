# The Cashflow Copilot course

This course teaches the whole project from zero, one small lesson at a time.

**How to use it:**
1. Read one lesson slowly.
2. Answer the "Check yourself" questions at the end, in your own words. Say them out loud, or write them in `docs/learn/MY_NOTES.md`.
3. Bring every doubt back to Claude. Answers are saved in [DOUBTS.md](DOUBTS.md). **No question is too basic.** Doubts get answered, and the lesson gets improved.
4. Move to the next lesson only when the check questions feel easy.

Each part answers one big question. Lessons marked ✅ are written; ⏳ are written after you finish the part before (so your doubts shape them).

---

## Part 1: The world. What problem exists?
| # | Lesson | You will understand | Status |
|---|---|---|---|
| 01 | [The story of money in a company](01_THE_MONEY_STORY.md) | Why companies wait for money, what "receivables" are, why late payment hurts, what an AR team does all day | ✅ |
| 02 | [The software a company runs on](02_CRM_ERP_BANK_EINVOICE.md) | CRM, ERP, email, bank statements and UAE e-invoicing, each with normal examples. Which software is real, which is free, and why we chose Odoo | ✅ |

## Part 2: The product. What do we sell, and to whom?
| # | Lesson | You will understand | Status |
|---|---|---|---|
| 03 | [The product story: you build it, they buy it, then what?](03_THE_PRODUCT_STORY.md) | The whole journey, from meeting a customer to the sale, the setup, the first day, month 3 and renewal. The pitch, the price, the competitors, the honest risks | ✅ |

## Part 3: How software is built. Basics first
| # | Lesson | You will understand | Status |
|---|---|---|---|
| 04 | [Software in one picture](04_SOFTWARE_IN_ONE_PICTURE.md) | Frontend, backend, database, API, server, cloud, using a restaurant analogy | ✅ |
| 05 | [How our system is designed, and why](05_SYSTEM_DESIGN_AND_WHY.md) | The full architecture, step by step. For each part: why this way, and why not the other way (comparisons) | ✅ |
| 05a | [Events: outbox, saga, polling, Debezium, Kafka](05a_EVENTS_OUTBOX_SAGA_KAFKA.md) | The dual-write problem and how the outbox solves it, CDC, Kafka from zero, why outbox + Kafka and not Kafka alone, sagas with Temporal | ✅ |
| 05b | [Cloud architecture from zero](05b_CLOUD_ARCHITECTURE.md) | AWS vs Azure building blocks, ECS vs EKS/AKS, Kubernetes, Helm, KEDA/Karpenter, Terraform, CI/CD, GitOps/ArgoCD, supply chain, DR, free credits safely | ✅ |
| 05c | [A to Z: one Monday, traced through every component](05c_A_TO_Z_ONE_DAY_TRACE.md) | Bank file at night → Temporal → rules → AI → outbox → Kafka → Odoo; then Priya's login (DNS, TLS, SSO, JWT, RLS), approvals, Omar, Rashid, a deploy, and what happens when each part breaks | ✅ |
| 06 | The tech stack, tool by tool | Every tool: what it is, what job it does here, what we compared it against | ⏳ |

## Part 4: The four careers inside this project
| # | Lesson | You will understand | Status |
|---|---|---|---|
| 07 | The AI engineering part | LLMs, agents, RAG, prompt injection, evals, the model gateway, fine-tuning, self-hosting with vLLM | ⏳ |
| 08 | The FDE part | What a forward deployed engineer does with this product at a real customer: discovery, integration, rollout, the case study | ⏳ |
| 09 | The cloud engineering part (hands-on; builds on 05b) | Docker, Kubernetes, Helm, ArgoCD, Terraform, AWS vs Azure, CI/CD, security, disaster recovery. **How to use free credits without getting a surprise bill** | ⏳ |
| 10 | The data engineering part (builds on 05a) | Events, the outbox, Kafka, CDC, lakehouse, dbt, and when you do NOT need Kafka | ⏳ |

## Part 5: The plan
| # | Lesson | You will understand | Status |
|---|---|---|---|
| 11 | The build plan explained | Milestones M0–M9, what you learn in each, which job role each one feeds, and the free and cheap resources at every step | ⏳ |
| 12 | Interviews and selling | How to talk about this project to a recruiter, an engineer, a CFO and a partner | ⏳ |

After Part 5, building starts at phase 0.1, and every build phase becomes a mini-lesson too.
