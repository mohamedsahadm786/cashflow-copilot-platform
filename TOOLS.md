# TOOLS.md — Stack, reasons and where each tool appears

- **Versions:** pin the exact version when the phase that introduces the tool starts. Check the latest stable release that day; don't trust memory.
- **ADRs:** see `docs/DECISIONS.md`.
- **Milestones:** see `docs/BUILD_PLAN.md`.

## Pinned versions (added as each phase introduces a tool; the lockfile `backend/uv.lock` is the exact truth)
| Tool | Version | Pinned in phase |
|---|---|---|
| Python (patch pinned in `backend/.python-version` and checked in CI since 2.5: 3.13.7 vs CI's 3.13.18 gave different mypy results) | 3.13.18 | 0.1 (patch 2.5) |
| uv | 0.13.7 | 0.1 |
| make (ezwinports, via winget) | 4.4.1 | 0.1 |
| ruff | 0.17.4 | 0.1 |
| mypy | 2.4.1 | 0.1 |
| pytest | 9.2.0 | 0.1 |
| pytest-asyncio | 1.4.1.post1 | 0.1 |
| hypothesis | 6.170.15 | 0.1 |
| pytest-timeout (120 s per integration test, `backend/tests/integration/conftest.py`; after a silent CI hang, BUILD_LOG #061) | 2.5.0 | 5.5 |
| pre-commit | 4.7.0 | 0.1 |
| pre-commit-hooks | v6.0.0 | 0.1 |
| gitleaks | v8.30.0 | 0.1 |
| GitHub CLI `gh` (laptop) | 2.103.3 | 0.2 |
| actions/checkout | v7.0.1 (SHA-pinned) | 0.2 |
| astral-sh/setup-uv | v10.3.3 (SHA-pinned) | 0.2 |
| Docker (laptop) | 29.2.0 | (0.6) |
| FastAPI | 0.162.4 | 1.1 |
| Starlette (via FastAPI) | 1.10.0 | 1.1 |
| Uvicorn (`[standard]`) | 0.54.0 | 1.1 |
| Pydantic / pydantic-settings | 2.14.3 / 2.16.2 | 1.1 |
| SQLAlchemy (`[asyncio]`) | 2.1.8 | 1.1 |
| asyncpg | 0.32.0 | 1.1 |
| redis (redis-py) | 8.1.0 | 1.1 |
| httpx2 (tests; Starlette's TestClient deprecated plain httpx) | 2.16.0 | 1.1 |
| defusedxml (+ types-defusedxml 0.7.0.20260504) | 0.7.1 | 1.7 |
| boto3 / botocore (+ boto3-stubs[s3] 1.43.123, mypy-boto3-s3 1.43.106) | 1.43.123 (30 Oct 2026; 1.44.3 skipped: 2 days old) | 1.7 |
| Node (laptop and CI) | 22.19.0 | 1.9 |
| npm (via `npx npm@11.21.1`; the bundled npm 10.9.3 crashes on this tree with `edgesOut` of null) | 11.21.1 | 1.9 |
| React / react-dom | 19.3.1 | 1.9 |
| Vite / @vitejs/plugin-react | 8.3.5 / 6.1.2 | 1.9 |
| TypeScript (5.9: typescript-eslint needs < 6.1 and openapi-typescript ^5) | 5.9.3 | 1.9 |
| TanStack Router / Query | 1.170.46 / 5.105.1 | 1.9 |
| Tailwind CSS (+ @tailwindcss/vite) | 4.3.3 | 1.9 |
| openapi-typescript / openapi-fetch | 7.13.0 / 0.17.0 | 1.9 |
| Vitest / jsdom (30.x needs Node ≥ 22.22.2) / Testing Library react · user-event · jest-dom | 5.0.5 / 29.1.1 / 16.3.3 · 14.6.8 · 7.0.1 | 1.9 |
| ESLint / typescript-eslint / react-hooks plugin / Prettier | 10.14.0 / 8.72.1 / 7.1.1 / 3.9.10 | 1.9 |
| actions/setup-node | v7.1.0 (`949feb24…`) | 1.9 |
| OpenTelemetry API / SDK / OTLP-HTTP exporter | 1.45.2 | 2.5 |
| OpenTelemetry instrumentation (FastAPI, SQLAlchemy, httpx) | 0.66b2 | 2.5 |
| temporalio `[opentelemetry]` extra (`TracingInterceptor`) | 1.35.0 | 2.5 |
| Jaeger all-in-one (laptop only, Compose `obs`, ADR-024) | 2.23.0 | 2.5 |
| Langfuse Cloud, EU region (SaaS, global-tier LLM spans only, ADR-024) | — | 2.5 |
| pypdf (backend: the contract/policy parser; 6.x as the corpus tools use; 7.x is a new major) | 6.21.4 (28 Oct 2026) | 3.5 |
| sentence-transformers (uv group `embed` only: worker-agents + the record tool; not CI) | 6.3.0 (11 Nov 2026) | 3.4 |
| torch, **CPU build from `https://download.pytorch.org/whl/cpu` only** (`[[tool.uv.index]] pytorch-cpu`, `explicit`; `[tool.uv.sources] torch`); `uv.lock` has no nvidia/cuda/triton package | 2.15.0+cpu (28 Oct 2026) | 3.4 |
| transformers (5.23+ skipped: < 14 days old) / tokenizers / huggingface-hub / safetensors | 5.22.2 / 0.23.3 / 2.4.0 / 0.8.0 | 3.4 |
| `embed` group transitive holds (`constraint-dependencies`; newer releases < 14 days old): numpy, cloudpickle, narwhals, regex, typer | 2.5.4 / 3.1.2 / 2.28.0 / 2026.11.9 / 0.29.1 | 3.4 |
| Embedding model **BAAI/bge-m3** (MIT), revision `5617a9f61b028005a4858fdac845db406aefb181`, float32 on CPU, 1,024 dims, `max_seq_length` 512 (ADR-025; `models.toml [embedding]`; HF cache `%USERPROFILE%\.cache\huggingface\hub`, 2.3 GB) | 2024-07-03 commit | 3.4 |
| **promptfoo** (attack generator only, offline: `npx promptfoo@0.125.1`, no global install, no `frontend/` dependency; telemetry, remote generation, sharing and updates off; generator `anthropic:messages:claude-haiku-5-5`; MIT; OpenAI agreed to acquire it in March 2026; ADR-027) | 0.125.1 (25 Oct 2026; ≥ 0.119.11, no advisory on 29 Nov 2026) | 3.8 |
| Node.js for promptfoo only (it needs ≥ 22.22; the laptop has 22.19): portable zip from nodejs.org, SHA-256 checked, `--node-dir` | 22.23.4 (20 Oct 2026) | 3.8 |
| pgvector (the Postgres image) / HNSW `m = 16`, `ef_construction = 64`, `hnsw.iterative_scan = strict_order` | 0.8.7 (`pgvector/pgvector:0.8.7-pg18`) | 1.1 / 3.4 |
| Apache Kafka, KRaft combined mode (Compose `events` only, ADR-033): `apache/kafka`, https://kafka.apache.org/community/downloads/ | **4.3.2** (23 Oct 2026; 4.4.0 of 22 Oct not taken: Debezium 3.7's Connect is 4.3.1) | 5.2 |
| Debezium Connect (Postgres connector + outbox event router; quay.io only), https://debezium.io/releases/3.7/ | **`quay.io/debezium/connect:3.7.1.Final`** (6 Nov 2026; Kafka Connect 4.3.1 inside) | 5.2 |
| **confluent-kafka** (Python client on librdkafka 2.16.0; `confluent_kafka.aio.AIOConsumer` for the consumers, plain `Producer` for the DLQ; ADR-034), https://pypi.org/project/confluent-kafka/ | **2.16.2** (18 Nov 2026, 14 days when pinned; code = 2.16.1; Windows cp313 wheel; no GitHub advisory on 2 Dec 2026) | 5.3 |
| **Container base: Python** `python:3.13.18-slim-trixie` by digest `sha256:168d3a5d…04e82a7` (both backend runtime targets and the builder; ADR-036) | **3.13.18** (25 Oct 2026; tag re-pushed 28 Nov 2026, the digest pinned) | 6.1 |
| **uv in the image** `ghcr.io/astral-sh/uv:0.13.9` by digest `sha256:d3b601f0…4db79a7d` (the laptop and CI keep 0.13.7) | **0.13.9** (17 Nov 2026) | 6.1 |
| **Container base: Node (build stage only)** `node:22.23.5-trixie-slim` by index digest `sha256:f0960f8d…62fb9e6` (Docker Hub API, 5 Dec 2026); npm 11.21.1 installed in the stage (the bundled npm 10 crashes on this tree) | **22.23.5** (11 Nov 2026) | 6.1 |
| **Container base: nginx** `nginx/nginx-unprivileged:1.30.7-alpine` by digest `sha256:0c53a1f2…5ec7bd` (uid 101, :8080; the old `nginxinc/` name misses the 1.30.7 fixes) | **1.30.7** (18 Nov 2026) | 6.1 |
| **Trivy** (CI: `aquasecurity/trivy-action` v0.36.0 @ `ed142fd0…`, `version: v0.76.2` set explicitly; laptop: `aquasec/trivy:0.76.2@sha256:8f6bb947…`) | **v0.76.2** (5 Nov 2026) | 6.1 |
| **hadolint** (CI: `hadolint/hadolint-action` v3.5.0 @ `06be81ba…`; laptop: `hadolint/hadolint:v2.15.1@sha256:32dac941…`) | **v2.15.1** (31 Jul 2026) | 6.1 |
| docker/setup-buildx-action / docker/build-push-action / actions/upload-artifact (SHA-pinned) | v4.4.1 @ `f87e5991…` / v7.4.0 @ `c3c9e263…` / v7.0.2 @ `cf430e03…` | 6.1 |
| **Kubernetes** (k3d node image `rancher/k3s:v1.37.2-k3s1` by digest `sha256:21ea6e0f…8c4332`; kubectl v1.37.2, SHA-256 from dl.k8s.io; kubeconform schemas 1.37.2 at kubernetes-json-schema `88b02355…`, CRDs-catalog `784ec895…`) | **1.37.2** (k8s 28 Oct 2026; k3s1 3 Nov 2026) | 6.2a |
| **Helm** (chart apiVersion v2, server-side apply; `make k8s-tools` into var/tools, SHA-256 from get.helm.sh) | **v4.3.2** (13 Nov 2026) | 6.2a |
| **k3d** (SHA-256 from the release checksums.txt; always given the k3s image) | **v5.9.0** (2 Jun 2026) | 6.2a |
| **kubeconform** (strict, offline cache) / **helm-unittest** (Helm plugin unpacked into var/tools) | **v0.8.0** (4 Jun 2026) / **1.2.1** (3 Oct 2026) | 6.2a |
| **CloudNativePG** operator (image by digest `sha256:f96f6be3…`) via chart `cloudnative-pg` 0.29.2 (.tgz SHA-256 `9df3f074…`) | **1.30.2** (17 Nov 2026) | 6.2a |
| **Strimzi** operator via its chart `strimzi-kafka-operator-helm-3-chart-1.3.1.tgz` (SHA-256 `a244949a…`, GitHub asset digest); operator image `quay.io/strimzi/operator:1.3.1` by digest `sha256:55460ee2…` (tag rebuilt 19 Nov 2026); CRD API `kafka.strimzi.io/v1` only | **1.3.1** (4 Nov 2026) | 6.2b |
| **Kafka on Kubernetes**: `quay.io/strimzi/kafka:1.3.1-kafka-4.3.2` by digest `sha256:bc23e15a…` (UBI 9 minimal, Java 21, uid 1001), KRaft node pools, one TLS + SCRAM-SHA-512 listener | **4.3.2** (23 Oct 2026; image rebuilt 19 Nov 2026) | 6.2b |
| **cashflow-connect** (our image, `deploy/connect/Dockerfile`): the Strimzi Kafka image above + Debezium Postgres plugin `debezium-connector-postgres-3.7.1.Final-plugin.tar.gz` (Maven Central; SHA-256 `0b2ec2bb…`, SHA-512 `d118c8eb…`) + `guava-33.7.2-android.jar` (29 Sep 2026; SHA-256 `b949fe97…`, replaces the base's 33.5.0: HIGH CVE) | Debezium **3.7.1.Final** (6 Nov 2026) | 6.2b |
| **PostgreSQL in Kubernetes** `ghcr.io/cloudnative-pg/postgresql:18.7-202611201711-standard-trixie` by digest `sha256:58278290…dc8669d6` (pgvector from PGDG; 0.8.7 in PGDG on 5 Dec 2026, the proof prints the installed version) | **18.7** (image 20 Nov 2026) | 6.2a |
| **Temporal** chart `temporal-1.8.0` (.tgz SHA-256 `e65b454d…`), server `temporalio/server:1.32.2` by digest `sha256:7bf69188…`, admin-tools 1.32.2 by digest `sha256:4a95866e…`; `postgres12_pgx`, no Elasticsearch | **1.32.2** (server 2 Nov, chart 3 Nov 2026) | 6.2a |
| Redis `redis:8.10.3-alpine` / RustFS `rustfs/rustfs:1.0.5` in k3d, by digest (`sha256:7958cfbb…` / `sha256:b81d16a9…`), same versions as Compose | 8.10.3 / 1.0.5 | 6.2a |
| **Argo CD** via chart `argo-cd` 10.18.3 (argoproj/argo-helm, 23 Nov 2026; .tgz SHA-256 `947e8567…` = the index digest); `quay.io/argoproj/argocd:v3.6.2` by digest `sha256:bbcc3b6e…`, Redis `ecr-public.aws.com/docker/library/redis:8.6.4-alpine` by digest `sha256:2cc044fc…`; renders charts with Helm 4.3.2; `make helm-check` runs our two health checks (Lua) on sample objects with **lupa 2.8** (PyPI, 15 Apr 2026; Lua 5.4, the scripts stay Lua 5.1 for Argo CD's gopher-lua) | **v3.6.2** (18 Nov 2026) | 6.3 |
| **soft-serve** (CI's in-cluster SSH git server only) `ghcr.io/charmbracelet/soft-serve:v0.12.4` by digest `sha256:740a313b…` | **v0.12.4** (23 Oct 2026) | 6.3 |
| **cosign** (sign, attest, verify; `make k8s-tools`, SHA-256 from `cosign_checksums.txt`: Windows `0a5abb35…`, Linux `318a99ad…`; CI uses the same download, not cosign-installer) | **v3.1.6** (25 Nov 2026; fixes 4 GHSAs) | 6.4 |
| **Kyverno** via chart `kyverno` 3.10.0 (kyverno.github.io, 11 Nov 2026; .tgz SHA-256 `55961392…` = the index digest); `ghcr.io/kyverno/kyverno:v1.20.0` `sha256:9de49c54…`, `kyvernopre` `sha256:339067e0…`, `readiness-checker` `sha256:6079a30d…` (same digests on reg.kyverno.io) | **v1.20.0** (11 Nov 2026) | 6.4 |
| **registry** (CNCF Distribution; the job-local / k3d registry) `registry:3.1.2@sha256:82f6ff4a…` | **3.1.2** | 6.4 |
| SBOM: **Trivy** v0.76.2 `--format cyclonedx` (replaces Syft from ADR-013: one scanner, already pinned); provenance: SLSA v1 by `scripts/supply_chain.py` | — | 6.4 |
| Ingress: k3s's bundled **Traefik** (`ingressClassName: traefik`); optional **Gateway API** `HTTPRoute` (standard channel). ingress-nginx not used (retired March 2026) | k3s 1.37.2's Traefik / Gateway API **v1.7.0** (29 Oct 2026) | 6.2a |
| **Terraform** (`required_version` exact; `make infra-tools` into var/tools, SHA-256 from releases.hashicorp.com; ADR-041) | **1.17.2** (11 Nov 2026) | 6.5 |
| **hashicorp/aws** provider (exact; `.terraform.lock.hcl` per root with h1 for linux_amd64, windows_amd64, darwin_arm64 + HashiCorp's zh list; CI `-lockfile=readonly`); via the EKS module: tls 4.4.2, time 0.14.2, cloudinit 2.4.1, null 3.3.2 | **6.74.0** (23 Nov 2026) | 6.5 |
| terraform-aws-modules **vpc** / **eks** (+ `//modules/karpenter`) | **6.9.0** (25 Nov 2026) / **21.30.2** (17 Nov 2026) | 6.5 |
| **tflint** + **tflint-ruleset-aws** (preinstalled into `TFLINT_PLUGIN_DIR` by checksum, no `--init` download) | **v0.66.0** (8 Nov 2026) / **0.50.0** (23 Oct 2026) | 6.5 |
| Trivy for Terraform (`trivy config`, MEDIUM+ fails, inline waivers with expiry; binary from `make infra-tools`, same version as CI) | v0.76.2 | 6.5 |
| **AWS CLI v2**: AWS CloudShell's own and the CI runner's (6.5b: no AWS credentials on the laptop; 2.42.4 if ever installed there) | **2.42.4** (25 Nov 2026) | 6.5 |
| aws-actions/configure-aws-credentials (SHA-pinned, OIDC, the `plan` job only) | **v6.3.1** @ `45666896…` (25 Nov 2026) | 6.5 |
| **EKS** Kubernetes 1.37 (standard support until 1 Dec 2027); add-ons vpc-cni `v1.23.2-eksbuild.12`, coredns `v1.14.7-eksbuild.35`, kube-proxy `v1.37.0-eksbuild.39`; eks-pod-identity-agent + aws-ebs-csi-driver = AWS's DEFAULT for 1.37 (printed by the plan; pin after the first session) | **1.37** | 6.5 |
| **AWS Region / account (6.5b)**: eu-north-1 (Stockholm), the project's projects-based Free plan account (home Region fixed; synthetic data only); me-central-1 for UAE customer accounts. EC2 types: the Free plan's six (c7i-flex.large system nodes, m7i-flex.large / c7i-flex.large for Karpenter, m7i-flex.large judge box), x86_64 | eu-north-1 | 6.5b |
| **RDS PostgreSQL** db.t4g.micro (pgvector **0.8.6** there; 0.8.7 on the laptop / CNPG: 6.6 proves the app on 0.8.6) | **18.7** | 6.5 |
| **ElastiCache Valkey** cache.t4g.micro in eu-north-1 (cache.t3.micro in me-central-1: no t4g cache nodes there), TLS + AUTH | **8.2** | 6.5 |
| Add-ons, IAM in 6.5, installed in 6.6: **Karpenter** (OCI chart `public.ecr.aws/karpenter/karpenter:1.15.3`, manifest `sha256:7fadb557…`), **AWS Load Balancer Controller** (chart 3.7.0; reference IAM policy committed, sha256 `0d028fc8…`), **External Secrets Operator**, **cert-manager**, **ExternalDNS** (chart 1.24.0) | **1.15.3** (20 Nov) / **3.7.0** (24 Nov) / **2.15.0** (10 Nov) / **1.21.3** (23 Oct) / **0.24.0** (23 Oct 2026) | 6.5 |
| **Judge box** (m7i-flex.large, 6.5b): Ubuntu 24.04 LTS amd64 (Canonical's SSM parameter), **k3s v1.37.2+k3s1** amd64 (SHA-256 `265b3ee6…`), install.sh at that tag (`ed01f89f…`), **ecr-credential-provider v1.37.0** linux/amd64 (`842e0fd8…`), all checked by cloud-init | k3s **v1.37.2+k3s1** (3 Nov 2026) | 6.5 |

## Application
| Tool | Why | ADR | Milestone |
|---|---|---|---|
| Python 3.12+ with uv | Fast, reproducible environments; one `pyproject.toml` | 002 | M0 |
| FastAPI + Uvicorn | Async API, OpenAPI out of the box | 002, 015 | M1 |
| SQLAlchemy 2 + Alembic | ORM and migrations | 003 | M1 |
| Pydantic v2 + pydantic-settings | Validation, typed config, LLM output schemas | — | M1 |
| Odoo 19 (`odoo:19.0-20261112`) + `postgres:17.12-alpine` | The demo ERP (`erp` profile); the connector speaks JSON-2 via `httpx2` 2.16 (now a runtime dependency) | 023 | M1 |
| defusedxml 0.7.1 | Reads camt.053 (and later PINT AE / MLS) XML from outside without DTDs or entities: blocks XXE and "billion laughs" (BLUEPRINT 21) | — | M1 |
| boto3 1.43.123 | The S3 client: the same code talks to RustFS on the laptop and S3 in the cloud (`storage/objects.py`, called via `asyncio.to_thread`) | 022 | M1 |
| PyJWT 2.15.1 (`[crypto]`, cryptography 50.0.2) + argon2-cffi 25.1.0 | ES256 access tokens, Argon2id password hashing (pinned in 1.4a; joserfc 1.8.0 skipped: 11 days old at the time) | 017 | M1 |
| Our own OIDC client (`httpx2` + PyJWT, no new library; Authlib dropped in 2.7, ADR-017 amendment) | OIDC SSO (Entra ID, Google) | 017 | M2 |
| Our own Gmail connector (`httpx2` against the Gmail REST API v1 and Google's token endpoint; no google-api-python-client / google-auth) | The AR mailbox (3.1b): watch, history, raw fetch, token refresh; `make gmail-connect` (RFC 8252 loopback consent) | — | M3 |
| Our own Salesforce connector (`httpx2` against the REST API **v68.0** and the OAuth token endpoint; no simple-salesforce / SDK) | The CRM (4.0): client credentials as a read-only integration user, SOQL with `queryAll` + `nextRecordsUrl`, the API budget from `Sforce-Limit-Info`; `make sf-seed` (PKCE admin login, Tooling API for the External ID field) | 021 | M4 |
| cloudflared quick tunnel (laptop only, installed separately, not a project dependency) | A temporary public HTTPS URL for `POST /webhooks/gmail` in demos (`docs/runbooks/gmail.md`) | **2026.10.7** (`winget install --id Cloudflare.cloudflared -e --version 2026.10.7`; built 30 Oct 2026) | M3 |
| React 19, Vite, TypeScript, TanStack Router/Query, Tailwind | Dashboard and review queues | 016 | M1 |
| openapi-typescript + openapi-fetch | Generated typed API client from the committed `frontend/src/api/openapi.json` (`make openapi`; a backend test and CI fail when it is stale). Chosen over orval: types only, no generated hooks to review | 015 | M1 |
| ruff, mypy/pyright, pytest, testcontainers | Lint, types, tests against real Postgres and Kafka | — | M0 |

## Data and events
| Tool | Why | ADR | Milestone |
|---|---|---|---|
| PostgreSQL 16+ (Docker host port **5433**) | System of record, RLS, JSONB, FTS | 003, 004 | M1 |
| pgvector | Similarity search inside Postgres | 003, 009 | M3 |
| Redis | Cache, rate limits, short-term memory | — | M1 |
| Temporal | Durable workflows, schedules, human-in-the-loop waits | 005 | M2 |
| Debezium (Kafka Connect) | Outbox CDC into Kafka. **Pinned 5.2:** `quay.io/debezium/connect:3.7.1.Final` (released 6 Nov 2026, https://debezium.io/releases/3.7/; bundles Kafka Connect 4.3.1; quay.io only, no Docker Hub tag) | 006, 033 | M5 |
| Apache Kafka (KRaft; Strimzi in Kubernetes) | Replayable, fan-out event log. **Pinned 5.2:** `apache/kafka:4.3.2` (released 23 Oct 2026, https://kafka.apache.org/community/downloads/; same 4.3 line as Debezium's Connect; 4.4.0 of 22 Oct not taken, ADR-033). **6.2b:** on Kubernetes through Strimzi 1.3.1 (Infrastructure table; ADR-038) | 006, 033, 038 | M5, M6 |
| confluent-kafka (Python, librdkafka) | The Kafka-mode consumers and the DLQ producer. **Pinned 5.3:** `confluent-kafka==2.16.2` (18 Nov 2026, https://pypi.org/project/confluent-kafka/; asyncio `AIOConsumer` non-experimental since 2.13.0; aiokafka 0.15.0 not taken, ADR-034) | 006, 033, 034 | M5 |
| Apache Iceberg + dbt-duckdb + DuckDB | Thin lakehouse for DSO and cash-forecast marts | 018 | M7 |
| RustFS (dev, S3-compatible) / S3 / Azure Blob | Documents, bank files, Iceberg, backups. MinIO dropped (no community images since Oct 2025) | 022 | M0/M6 |

## AI
| Tool | Why | ADR | Milestone |
|---|---|---|---|
| Own LLM gateway (`llm/gateway.py`) | Residency tiers, task routing, caching, metering, breakers | 007 | M2 |
| Anthropic API (Haiku 5.5 / Sonnet 5.5) and OpenAI API | `global` tier | 007 | M2 |
| OpenRouter (the same Claude models, pinned to Anthropic as the only upstream; no new package: the pinned `openai` SDK with OpenRouter's base URL) | `global` tier only: a second paid path when the Anthropic account can't be used (`LLM_GLOBAL_PRIMARY=openrouter`) | 031 | M4 |
| Azure OpenAI UAE North (Regional), Core42 Compass, OCI GenAI Abu Dhabi | `uae_managed` tier | 007 | M8 |
| vLLM production-stack | `uae_selfhosted` tier, on GPU only | 014 | M8 |
| Own bounded tool loop (`disputes/agent.py`, ~300 lines on the gateway's `complete_turn`) | The dispute agent inside one Temporal activity: ≤ 8 tool calls, ≤ 60 s. **Not LangGraph** (decided 26 Nov 2026): Temporal is the durable state machine, the gateway owns every model call, no new dependency | 008, 026 | M3 |
| PageIndex (the idea, built in 3.5: our numbering parser + Haiku summaries + outline navigation checked in code; not the VectifyAI package) | Contract and policy navigation | 009 | M3 |
| Multilingual embeddings: **BAAI/bge-m3** on CPU, chosen by measurement in 3.4 over Qwen3-Embedding-0.6B (gte-multilingual-base could not run under the 14-day rule) | Arabic and English retrieval | 009, 025 | M3 |
| MCP Python SDK **mcp==2.3.0** (2 Oct 2026; no open advisory; sse-starlette held at 3.7.0 by the 14-day rule). Protocol only: the OAuth authorization server is ours, in the API (4.4) | Product MCP server (Streamable HTTP, stateless; 2026-07-28 + the 2025-11-25 handshake) | 030 | M4 |
| promptfoo (3.8: offline attack generator only; our pytest-style harness judges, ADR-027), Ragas, pytest eval harness | Red-teaming, retrieval metrics, gated evals | 010, 027 | M2+ |
| Langfuse (Cloud EU now for `global`; self-hosted for UAE tiers later) | LLM traces, eval scores, cost | 010, 020, 024 | M2 |
| PEFT/TRL (GPU only: Colab or cloud) | Bilingual LoRA fine-tune experiment | 019 | M8 |

## Platform and cloud
| Tool | Why | ADR | Milestone |
|---|---|---|---|
| Docker + Compose profiles | Daily dev on 8 GB RAM | 011 | M0 |
| k3d | Local Kubernetes for Helm and ArgoCD (6.2a: `make k3d-core`, runbook `docs/runbooks/k3d.md`) | 011, 037 | M6 |
| Helm 4 | One app chart, every environment; data services as separate releases (CloudNativePG, platform-dev, Temporal chart) | 011, 037 | M6 |
| ArgoCD | GitOps app-of-apps (6.3: `make k3d-argocd`, runbook `docs/runbooks/argocd.md`) | 011, 039 | M6 |
| Kyverno | Admit only our signed images + allowlisted third-party digests (6.4) | 013, 040 | M6 |
| GitHub Actions + OIDC | CI/CD with no stored cloud keys | 013 | M0/M6 |
| Trivy, cosign | Scan, SBOM (CycloneDX), sign + attest with our key (6.4, runbook `docs/runbooks/supply-chain.md`) | 013, 040 | M6 |
| Terraform | AWS (6.5: `infra/aws`, runbook `docs/runbooks/aws.md`) and Azure (6.7) infrastructure as code | 012, 041 | M6 |
| AWS (eu-north-1 for the project's account, me-central-1 for UAE customers): EKS (Pod Identity), Karpenter, RDS, ElastiCache Valkey, S3, KMS, Secrets Manager, ECR, Budgets | Primary cloud (6.5: bootstrap kept, demo env per session, judge box) | 012, 041 | M6 |
| Azure UAE North: AKS, Postgres Flexible, Blob, Key Vault | DR and BYOC proof | 012 | M6 |
| External Secrets Operator | Cloud secrets into Kubernetes | — | M6 |
| KEDA | Scale workers on queue depth; GPU scale-to-zero | 014 | M8 |
| RDS PITR + pg_dump CronJob (+ logical replication, stretch) | Backups and cross-cloud restore drill (WAL-G/pgBackRest can't run on RDS) | 012 | M6 |

## Observability and testing
| Tool | Why | ADR | Milestone |
|---|---|---|---|
| OpenTelemetry SDK + Collector (GenAI semconv) | One instrumentation layer (SDK in 2.5; Collector with Tempo) | 020, 024 | M2 |
| Jaeger | Laptop trace viewer until Tempo + Grafana | 024 | M2 (removed in M4) |
| Prometheus, Grafana, Loki, Tempo | Metrics, dashboards, logs, traces | 020 | M4 |
| k6 or Locust | Load tests (including Kafka vs Postgres-poller crossover) | 006 | M7 |

## Dropped from the April plan (and why)
- **MongoDB, Neo4j, Qdrant:** Postgres covers them.
- **LlamaIndex, GPTCache:** gateway and provider caching cover them.
- **Celery:** replaced by Temporal.
- **Strawberry/Apollo GraphQL:** REST + OpenAPI instead.
- **K3s on one EC2:** replaced by EKS/AKS with Terraform.
- **Jaeger:** Tempo instead in the cloud; kept as the laptop-only viewer until M4 (ADR-024).
- **DPO on Llama 3.1 8B:** replaced by the bilingual experiment (ADR-019).

## Hard rules
- **No CUDA or GPU packages on the laptop.** Torch comes from the CPU index only (`https://download.pytorch.org/whl/cpu`). GPU dependencies live in a separate group and are installed only on GPU machines.
- **Never leave GPU nodes or clusters running after a demo.** Run `terraform destroy`.
- **Cloud accounts:**
  - Budget alerts in the first apply (the bootstrap): AWS $10 / $40 / $80 actual, gross of credits, forecast alert at the $91 credit (6.5b, ADR-041).
  - MFA on, no root use, no keys in Git (CI uses OIDC).
  - Everything via Terraform.
  - Request GPU quota weeks early.
  - Start the 30-day Azure credit only when phases 6.7–6.8 are ready.
  - Full list: `docs/learn/05b_CLOUD_ARCHITECTURE.md`, part J.
- **Employer GPU server:** client-only calls to its existing vLLM endpoint. Nothing is ever copied to or left on it (ADR-014 amendment).

## Accepted audit findings
- **minimatch 7.0–11.0, GHSA-g3hv-75wg-m249 (moderate, ReDoS in glob patterns)**, 16 Nov 2026: dev-only, via ESLint 10.14 / typescript-eslint 8.72.1. The only patterns are our own lint config, never user input; `npm audit --omit=dev` = 0. The fix needs releases under 14 days old. Re-check when ESLint ≥ 10.15 is 14 days old.
