# TOOLS.md — Tech Stack, Versions & Phase Usage

## Backend

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| FastAPI | 0.110+ | 5, 7–9, 12–13, 32–35 | App server, REST + GraphQL endpoints |
| Uvicorn + Gunicorn | latest | 5 | ASGI runner; 1 worker (dev), 4×3 replicas (prod) |
| Strawberry GraphQL | 0.217+ | 12, 46–53 | Type-safe GraphQL schema inside FastAPI |
| Pydantic Settings | 2.x | 4 | Env var config with type validation |
| SQLAlchemy | 2.x | 6, 8 | ORM; auto-tenant-filter base model |
| Alembic | latest | 3, 6 | DB migrations |
| python-jose | 3.3+ | 7 | JWT generation and validation |
| passlib[bcrypt] | 1.7+ | 7 | Password hashing |
| Fernet (cryptography) | latest | 23 | Encrypt stored third-party credentials |
| structlog | 24.x | 5 | Structured JSON logging |
| slowapi | 0.1.9+ | 44 | FastAPI rate limiting backed by Redis |
| pybreaker | 1.1+ | 43 | Circuit breaker for external dependencies |
| httpx | latest | 32 | Async HTTP client for vLLM backend calls |

## Async & Events

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| Celery | 5.3+ | 16–20, 27–29, 38, 40, 42 | Async task queue; retries, DLQ built-in |
| Celery Beat | (Celery) | 16–20, 38, 42, 44 | Single scheduler — one process always |
| Redis | 7.x | 4, 33–34, 42–44 | Celery broker + all caches + rate-limit counters |
| Apache Kafka | 3.6+ KRaft | 22, 36–41 | Durable event log; fan-out to multiple consumers |
| kafka-python | 2.x | 22, 36–41 | Python Kafka producer/consumer |

## Data Stores

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| PostgreSQL | 16 | 3, 6–9, 45 | ACID relational data (invoices, customers, disputes) |
| PgBouncer | latest | 45 | Connection pooler; split read/write to replica |
| MongoDB | 7 Community | 36–39 | Agent execution traces (nested docs) |
| Qdrant | 1.7+ | 25–27, 34 | Vector DB; per-tenant collections |
| Neo4j | 5 Community | 29–30 | Graph DB; customer relationships; GraphRAG |
| MinIO | latest | 24 | Local S3-compatible object storage for PDFs |
| AWS S3 | n/a | 64 | Production blob storage (swap from MinIO) |

## LLM & AI

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| OpenAI API | gpt-4o / gpt-4o-mini | 32–39 | Default LLM backend (all environments) |
| vLLM | 0.3+ | 62–63 | Self-hosted LLM serving on Azure GPU VM ONLY |
| Llama 3.1 8B | Meta (HF) | 61–63 | Base model for DPO fine-tuning + vLLM serving |
| sentence-transformers | 2.3+ | 26 | Local CPU embedding with BGE model |
| BAAI/bge-large-en-v1.5 | latest | 26–27 | Embedding model (1024 dims, CPU-runnable) |
| LangGraph | 0.0.26+ | 36–39 | Multi-step agent state machines |
| LlamaIndex | 0.10+ | 27 | Vector RAG retrieval framework |
| PageIndex (vectifyai) | latest | 28 | Vectorless tree-navigation for long structured PDFs |
| Guardrails AI | 0.4+ | 35 | Output validation: PII, grounded numbers, schema, jailbreak |
| TRL (HuggingFace) | latest | 61 | DPO fine-tuning — Google Colab T4 ONLY |
| PEFT | latest | 61–62 | QLoRA adapters for Llama — Azure VM ONLY |
| GPTCache | latest | 33–34 | Two-tier LLM caching (exact-match + semantic 0.97) |

## Integrations

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| simple-salesforce | latest | 16 | Salesforce REST API client |
| odoorpc | latest | 18–19 | Odoo XML-RPC client for invoice sync |
| google-auth + googleapiclient | latest | 21, 40 | Gmail API (inbound + outbound email) |
| paramiko | latest | 20 | SFTP client for bank statement ingestion |

## Frontend

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| React | 18.x | 10–11, 46–53 | UI framework |
| TypeScript | 5.x | 10 | Type safety |
| Vite | 5.x | 10 | Build tool + dev server; content-hashed output |
| Tailwind CSS | 3.x | 10 | Utility-first styling |
| Apollo Client | 3.x | 10, 12, 46–53 | GraphQL client |
| React Router | 6.x | 11 | Client-side routing (16 pages) |

## Infrastructure & DevOps

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| Docker + Compose v2 | latest | 2, 17 | All local services; Compose profiles for RAM control |
| Nginx | 1.25 alpine | 13, 42 | Reverse proxy + edge rate limit + static asset cache |
| K3s | latest | 64 | Lightweight Kubernetes for AWS EC2 production |
| GitHub Actions | n/a | 64–65 | CI/CD (ruff lint + pytest + Docker push) |
| ngrok | latest | 21–22 | Expose localhost for webhook testing |

## Observability & Evaluation

| Tool | Version | Used in phases | Purpose |
|---|---|---|---|
| Prometheus | 2.x | 54 | Metrics scraping from all services |
| Grafana | latest | 55 | 4 dashboards: system / agents / business KPIs / LLM economics |
| Loki + Promtail | latest | 56 | Log aggregation, queryable from Grafana |
| Jaeger + OpenTelemetry | latest | 57 | Distributed tracing end-to-end |
| Langfuse (self-hosted) | latest | 58 | Per-LLM-call cost / latency / prompt tracking |
| Ragas | 0.1.1+ | 31 | RAG quality metrics: precision, recall, faithfulness |
| Locust | 2.20+ | 59 | Load testing at 500 concurrent users |

## Requirements Files

| File | Where installed | Contains |
|---|---|---|
| `requirements-dev.txt` | Laptop + AWS EC2 | All deps, CPU-only torch |
| `requirements-prod.txt` | AWS EC2 | Same as dev |
| `requirements-vllm.txt` | Azure GPU VM ONLY | + torch+CUDA, vllm, flash-attn, bitsandbytes, peft |

> **Never install `requirements-vllm.txt` on your laptop or AWS EC2.**
