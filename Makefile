# Cashflow Copilot: developer commands. Run `make help` to list them.
# Targets are added phase by phase; every target here works today.

UV := uv run --project backend
RUFF := $(UV) ruff
RUFF_CFG := --config backend/pyproject.toml
# Corpus tools are stand-alone scripts with their own dependencies (no backend venv).
CORPUS_RUN := uv run --no-project --with pypdf==6.* --with mypy==2.4.1 --with pytest==9.2.0

.PHONY: schema-check chaos-drill outbox-backfill kafka-consumers dlq-list dlq-replay events-consumers-proof events-up events-down debezium-register kafka-topics kafka-tail events-kafka-proof eval-tone eval-tone-record tone-spotcheck-check tone-spotcheck-import-md tone-spotcheck-score tone-items-record tone-items-check tone-labels-check tone-labels-import-md einvoice-submit einvoice-rotate collections-scan collections-record crm-connect crm-sync crm-disconnect sf-seed test-salesforce corpus-crm demo-live demo-contact demo-contact-remove demo-cost demo-disputes demo-saga redteam-generate redteam-record index-documents embed-install embed-backfill gmail-connect gmail-disconnect mail-sync eval eval-gate prompt-lock sso-config invite obs-up obs-down help install hooks lint format typecheck test demo seed-demo openapi fe-install fe-check web eval-cash llm-smoke worker agents workflow-proof events events-proof schedules intake-proof test-int temporal-test-server keys api db-upgrade db-downgrade db-revision db-sql corpus-check corpus-repair check env up up-lite down ps logs reset erp-up erp-down odoo-init odoo-seed odoo-init-test test-odoo

help:  ## List the available commands
	@echo "install    Create backend/.venv with all dev tools"
	@echo "hooks      Install the git pre-commit hooks"
	@echo "lint       ruff lint + format check"
	@echo "format     Auto-fix lint issues and format the code"
	@echo "typecheck  mypy (strict)"
	@echo "test       Unit tests"
	@echo "corpus-check  validate the demo data + mypy + tests for the corpus tools"
	@echo "corpus-repair Rename + re-date the demo corpus and rebuild master_data.json"
	@echo "check      lint + typecheck + test + corpus-check (what CI runs)"
	@echo "demo       Fresh demo data (reset + seed); then make api + make web (docs/demo/DEMO_M1.md)"
	@echo "seed-demo  Load the Rimalcrest demo tenant: users, ERP, 13 bank files, matched"
	@echo "openapi    Export the OpenAPI file and regenerate the frontend client types"
	@echo "fe-install / fe-check / web   Frontend: install, check (what CI runs), dev server"
	@echo "llm-smoke  2 real model calls through the gateway (record + live, cache check; costs cents)"
	@echo "schedules  Create/update the tenants' schedules; intake-proof = the 2.3c proof (drop a file, matched)"
	@echo "mail-sync  Sync a tenant's mailboxes now: TENANT=rimalcrest (make up + make worker first)"
	@echo "demo-disputes / demo-saga   3.9 demo: the mailbox's disputes from the recordings, then the saga's steps by hand"
	@echo "demo-live  3.10 live Demo 3 prep (make up first): make demo + fake mailbox send-only + stale schedules pruned + agent data checked, no model calls (p=password)"
	@echo "demo-contact / demo-contact-remove   3.10: DEMO_SENDER_EMAIL (.env) as a contact: TENANT=rimalcrest CUSTOMER=alnoormedical NAME=\"...\""
	@echo "demo-cost  3.10: every model call of one email or dispute + the total (read-only): TENANT=rimalcrest [EMAIL_ID=...|DISPUTE=D-...]"
	@echo "embed-install   Add the local embedding model's packages (CPU torch, sentence-transformers) to backend/.venv"
	@echo "embed-backfill  Index a tenant's past disputes + emails for search: TENANT=rimalcrest (replay unless LLM_MODE says otherwise)"
	@echo "index-documents Store + parse + summarize a tenant's MSAs and policies (3.5): TENANT=rimalcrest (replay unless LLM_MODE says otherwise)"
	@echo "gmail-connect     Connect a real Gmail mailbox: TENANT=… MAILBOX=… TOPIC=… (docs/runbooks/gmail.md)"
	@echo "gmail-disconnect  Stop its watch and disable it: TENANT=… [MAILBOX=…]"
	@echo "crm-connect       Connect a Salesforce org (4.0): TENANT=… DOMAIN=<my-domain>.my.salesforce.com (or DOMAIN=fake://corpus) (docs/runbooks/salesforce.md)"
	@echo "crm-sync          Sync a tenant's CRM + evaluate sales holds now: TENANT=…"
	@echo "crm-disconnect    Disable the CRM, release its sales holds: TENANT=…"
	@echo "sf-seed           Load the demo CRM into the real org: DOMAIN=… (plan only) then YES=1 (browser login as admin)"
	@echo "test-salesforce   Contract tests against the real org (SF_CONTRACT_* env vars)"
	@echo "events     The event bus (outbox poller + signaller); events-proof = the 2.3b proof"
	@echo "events-up  5.2: Postgres + Kafka + Debezium (stops temporal, s3, redis); events-down; debezium-register; kafka-topics; kafka-tail TOPIC=…; events-kafka-proof"
	@echo "schema-check     5.4: event schema compatibility vs BASE (default origin/main)"
	@echo "chaos-drill      5.5: the live chaos drill [SCENARIO=…]; outbox-backfill TENANT=… SINCE=… UNTIL=…"
	@echo "kafka-consumers  5.3: the Kafka-mode consumers (EVENTS_BACKEND=kafka); [CONSUMER=…]; dlq-list CONSUMER=…; dlq-replay CONSUMER=… OFFSET=…; events-consumers-proof"
	@echo "agents     The AI worker (llm queue, at most 4 model calls at once)"
	@echo "worker     The Temporal worker (queues wf + io); workflow-proof = the 2.3 kill-the-worker proof"
	@echo "eval       The eval gate (2.6): replay every suite vs evals/baselines (w=1 rewrites them)"
	@echo "redteam-generate  3.8: promptfoo offline (Node >= 22.22; NODE_DIR=…) → a NEW evals/redteam/attacks_vN.json: OUT=attacks_v2.json"
	@echo "redteam-record    3.8: record the red-team suite live (Postgres up; ~$$2; then make eval w=1)"
	@echo "eval-cash  Print the cash rules eval line by line"
	@echo "test-int   Integration tests against the Docker stack (make up first)"
	@echo "api        Run the API on http://localhost:8000 (make up first)"
	@echo "db-upgrade / db-downgrade   Apply / undo all migrations on the dev DB"
	@echo "db-revision m=\"...\" id=0002   Generate a migration from the models"
	@echo "db-sql     Print the SQL that db-upgrade would run (for review)"
	@echo "env        Create .env with random local secrets (once)"
	@echo "up-lite    Only Postgres + Redis + RustFS (enough for the app and the demo)"
	@echo "up / down  Start / stop the core Docker profile (Postgres, Redis, Temporal, S3)"
	@echo "ps / logs  Container status / follow logs"
	@echo "reset      Stop and DELETE the local Docker data volumes"
	@echo "images     6.1: build the production images; images-scan (hadolint + Trivy); images-smoke (the proof); images-size"
	@echo "app-up / app-down   6.1: run the built images against core (http://localhost:8080)"
	@echo "k8s-tools / helm-check   6.2a: pinned tools into var/tools (checksums); lint + unit tests + kubeconform (offline)"
	@echo "tf-check / aws-cost       6.5: terraform fmt + validate + tflint + trivy (offline); the AWS cost table"
	@echo "aws-demo-up / aws-demo-down / aws-cost-check   6.5: a guarded EKS demo session (CONFIRM=yes-i-accept-charges), then what is still billable"
	@echo "k3d-core   6.2a: k3d-up, k3d-images, k3d-tls, k3d-secrets, k3d-deps, k3d-install, k3d-test (https://cashflow.localhost:8443); k3d-proof; k3d-down"
	@echo "k3d-argocd 6.3: the GitOps way: cluster, images, TLS, Secrets, Argo CD, the root app (deploy/argocd); argocd-status / argocd-ui / argocd-proof; argocd-repo-key(-revoke)"

install:  ## Create the virtual environment from the lockfile
	uv sync --project backend --frozen

hooks: install  ## Install the pre-commit hooks into .git
	$(UV) pre-commit install

lint:
	$(RUFF) check backend
	$(RUFF) format --check backend
	$(RUFF) check $(RUFF_CFG) corpus/tools evals
	$(RUFF) format --check $(RUFF_CFG) corpus/tools evals

format:
	$(RUFF) check --fix backend
	$(RUFF) format backend
	$(RUFF) check --fix $(RUFF_CFG) corpus/tools evals
	$(RUFF) format $(RUFF_CFG) corpus/tools evals

typecheck:
	cd backend && uv run mypy

test:  ## Unit + API tests (no Docker needed)
	cd backend && uv run pytest -m "not integration and not odoo and not salesforce"

demo:  ## Fresh demo data: empty the dev DB, migrate, seed Rimalcrest (make up first; p=... sets the password)
	$(MAKE) db-downgrade db-upgrade
	$(MAKE) seed-demo p="$(p)"
	@echo "now run 'make api' and 'make web' in two terminals; the script is docs/demo/DEMO_M1.md"

# 3.10: LLM_MODE forced to replay for `make demo`'s seed and the prep (never a live call here).
demo-live: export LLM_MODE := replay
demo-live:  ## 3.10: the live Demo 3's tenant (make up first; p=... sets the password): docs/demo/DEMO_M3.md
	$(MAKE) demo p="$(p)"
	cd backend && uv run python -m cashflow.demo.live --tenant "$(or $(TENANT),rimalcrest)"

demo-contact:  ## 3.10: the address in .env DEMO_SENDER_EMAIL as a contact of a customer: TENANT=… CUSTOMER=alnoormedical NAME="…" [ROLE=billing (4.1: the AR contact)]
	cd backend && uv run python -m cashflow.demo.contact add --tenant "$(or $(TENANT),rimalcrest)" --customer "$(CUSTOMER)" --name "$(NAME)" $(if $(ROLE),--role $(ROLE),)

demo-contact-remove:  ## 3.10: remove it again (or take it off the allowlist if a reply names it): TENANT=… CUSTOMER=…
	cd backend && uv run python -m cashflow.demo.contact remove --tenant "$(or $(TENANT),rimalcrest)" --customer "$(CUSTOMER)"

demo-cost:  ## 3.10: every llm_usage row of one email or dispute and the total (read-only): TENANT=… [EMAIL_ID=…|DISPUTE=D-…]
	cd backend && uv run python -m cashflow.demo.cost --tenant "$(or $(TENANT),rimalcrest)" $(if $(EMAIL_ID),--email-id "$(EMAIL_ID)",) $(if $(DISPUTE),--dispute "$(DISPUTE)",)

demo-disputes:  ## 3.9: the fake mailbox's sync + triage with the production activities, from the recordings (after make demo; r=1 records what is missing)
	cd backend && uv run python -m cashflow.demo.disputes triage --tenant "$(or $(TENANT),rimalcrest)" $(if $(r),--record,)

demo-saga:  ## 3.9: the credit-note saga's steps for approved disputes, and the send of approved replies (after make demo-disputes + a person's approval)
	cd backend && uv run python -m cashflow.demo.disputes saga --tenant "$(or $(TENANT),rimalcrest)"

collections-scan:  ## 4.1: the collection cases once, no Temporal (scan, draft, send approved): TENANT=… [TODAY=YYYY-MM-DD] [NO_MODEL=1]
	cd backend && uv run python -m cashflow.collections.run --tenant "$(or $(TENANT),rimalcrest)" $(if $(TODAY),--today $(TODAY),) $(if $(NO_MODEL),--no-model,)

einvoice-submit:  ## 4.3 (dev only): our invoice as PINT AE to the mock ASP, which calls our webhook back (make api running, or IN_PROCESS=1): TENANT=… INVOICE=INV-… [OUTCOME=AP|RE] [REASON="…"] [CODE=BV|SV|FD]
	cd backend && uv run python -m cashflow.einvoice.run submit --tenant "$(or $(TENANT),rimalcrest)" --invoice "$(INVOICE)" $(if $(OUTCOME),--outcome $(OUTCOME),) $(if $(REASON),--reason "$(REASON)",) $(if $(CODE),--code $(CODE),) $(if $(IN_PROCESS),--in-process,)

einvoice-rotate:  ## 4.3 (dev only): a new webhook secret for the tenant's ASP connection; the previous one still verifies: TENANT=…
	cd backend && uv run python -m cashflow.einvoice.run rotate --tenant "$(or $(TENANT),rimalcrest)"

collections-record:  ## 4.1: record the collections eval live (AI credit; capped at $$1.50; LLM_GLOBAL_PRIMARY=openrouter in the environment = via OpenRouter, ADR-031), then make eval w=1
	cd backend && uv run python ../evals/collections/run_collections.py --mode record

tone-items-record:  ## 4.2: record the 50 tone items live (production drafts + tone-flawed variants; AI credit, capped at $$0.60; LLM_GLOBAL_PRIMARY=openrouter = via OpenRouter); refuses once labelled
	cd backend && uv run python ../evals/collections_tone/generate_tone_items.py --mode record

tone-items-check:  ## 4.2: replay the tone items from the recordings and compare with items.jsonl / item_keys.jsonl ($$0, offline)
	cd backend && uv run python ../evals/collections_tone/generate_tone_items.py

tone-labels-check:  ## 4.2: validate evals/collections_tone/LABEL_SHEET.csv (good/bad, a reason for bad, all 50, ids and texts unchanged)
	cd backend && uv run python ../evals/collections_tone/tone_labels.py check

tone-labels-import-md:  ## 4.2: copy the labels from LABEL_SHEET.md into LABEL_SHEET.csv (if you labelled in VS Code), then check
	cd backend && uv run python ../evals/collections_tone/tone_labels.py import-md

eval-tone:  ## 4.2: the tone judge vs the designed labels, replayed ($$0, offline); writes evals/reports/4.2_tone_judge.md
	cd backend && uv run python ../evals/collections_tone/run_tone.py --write

eval-tone-record:  ## 4.2: run the tone judges live (AI credit, hard cap $$0.60 for all runs; LLM_GLOBAL_PRIMARY=openrouter = via OpenRouter)
	cd backend && uv run python ../evals/collections_tone/run_tone.py --mode record

tone-spotcheck-check:  ## 4.2: validate evals/collections_tone/SPOTCHECK_20.csv (good/bad, a reason for bad, the 20 ids, texts unchanged)
	cd backend && uv run python ../evals/collections_tone/spotcheck.py check

tone-spotcheck-import-md:  ## 4.2: copy the labels from SPOTCHECK_20.md into SPOTCHECK_20.csv, then check
	cd backend && uv run python ../evals/collections_tone/spotcheck.py import-md

tone-spotcheck-score:  ## 4.2: once the 20 are labelled: kappa human vs each judge and human vs designed ($$0, replay)
	cd backend && uv run python ../evals/collections_tone/spotcheck.py score

seed-demo:  ## Load the Rimalcrest demo tenant (Postgres + RustFS up; p=... sets the password)
	cd backend && uv run python -m cashflow.demo.seed $(if $(p),--password "$(p)",)

openapi:  ## Export the API's OpenAPI file and regenerate the frontend's typed client
	cd backend && uv run python -m cashflow.api.openapi_export
	cd frontend && npm run gen:api

fe-install:  ## Frontend dependencies, exactly as package-lock.json says (npm 11: npm 10 crashes on this tree)
	cd frontend && npx -y npm@11.21.1 ci --no-fund

fe-check:  ## Frontend: types, lint, format, component tests, production build
	cd frontend && npm run typecheck && npm run lint && npm run format:check && npm test && npx vite build

web:  ## Frontend dev server on http://localhost:5173 (make api in another terminal)
	cd frontend && npx vite

embed-install:  ## 3.4: the `embed` group (CPU torch from the PyTorch CPU index only, sentence-transformers): worker-agents live/record and the record tool
	uv sync --project backend --frozen --group embed

index-documents:  ## 3.5: a tenant's MSAs + policies → section trees with summaries: TENANT=rimalcrest (make up-lite first)
	cd backend && uv run python -m cashflow.documents.index_documents --tenant "$(TENANT)"

embed-backfill:  ## 3.4: index a tenant for search (disputes + work emails): TENANT=rimalcrest (make up first)
	cd backend && uv run python -m cashflow.search.backfill --tenant "$(TENANT)"

eval:  ## Eval gate (2.6): replay every suite, compare with evals/baselines (w=1 rewrites them)
	cd backend && uv run python ../evals/gate.py $(if $(w),--write,)

redteam-generate:  ## 3.8: promptfoo (offline generator, Anthropic key only) → a new attack file: OUT=attacks_v2.json [NODE_DIR=portable node]
	cd backend && uv run python ../evals/redteam/generate.py --out "$(OUT)" $(if $(NODE_DIR),--node-dir "$(NODE_DIR)",)

redteam-record:  ## 3.8: record the red-team suite with real model calls (Postgres up + migrated; capped at $$2.90)
	cd backend && uv run python ../evals/redteam/run_redteam.py --mode record

eval-gate:  ## CI: the gate against another ref's baselines (BASE=origin/main SUMMARY=file)
	cd backend && uv run python ../evals/gate.py --base $(BASE) $(if $(SUMMARY),--summary $(SUMMARY),)

sso-config:  ## SSO for a tenant (2.7): TENANT=… PROVIDER=entra|google DIRECTORY=<entra id> DOMAINS=a.com,b.com
	cd backend && uv run python -m cashflow.auth.sso_admin config --tenant "$(TENANT)" --provider "$(PROVIDER)" $(if $(DIRECTORY),--directory "$(DIRECTORY)",) --domains "$(DOMAINS)"

invite:  ## Invite an SSO-only user (2.7): TENANT=… EMAIL=… ROLE=analyst NAME="…"
	cd backend && uv run python -m cashflow.auth.sso_admin invite --tenant "$(TENANT)" --email "$(EMAIL)" --role "$(ROLE)" $(if $(NAME),--name "$(NAME)",)

prompt-lock:  ## Lock new prompt files (released prompts are immutable: 2.6)
	cd backend && uv run python -m cashflow.llm.prompt_lock

eval-cash:  ## Print the cash rules eval line by line (the gate is `make eval`)
	cd backend && uv run python ../evals/cash/run.py

worker:  ## The Temporal worker: queues wf + io (make up first; WORKFLOWS_BACKEND=temporal sends uploads to it)
	cd backend && uv run python -m cashflow.workflows.worker

agents:  ## The worker-agents process: the llm queue (AI steps), LLM_MODE decides replay/record/live (make up first)
	cd backend && uv run python -m cashflow.workflows.agents_worker

workflow-proof:  ## 2.3 proof: kill the worker mid-workflow, a new one finishes it (make up + make demo first)
	cd backend && uv run python -m cashflow.workflows.proof

events:  ## The Postgres-mode event bus: outbox poller + consumers (make up first)
	cd backend && uv run python -m cashflow.events.run

events-proof:  ## 2.3b proof: approvals end their workflows via the outbox; the bus killed and restarted loses nothing (make up + make demo first)
	cd backend && uv run python -m cashflow.events.proof

schedules:  ## Create or update every tenant's Temporal schedules (bank poll 10 min, ERP and mail sync 15 min, mail watch renewal daily)
	cd backend && uv run python -m cashflow.workflows.schedules

gmail-connect:  ## Connect a real Gmail mailbox (3.1b): TENANT=… MAILBOX=… TOPIC=projects/<id>/topics/<name> (docs/runbooks/gmail.md)
	cd backend && uv run python -m cashflow.connectors.mail.gmail_connect connect --tenant "$(TENANT)" --mailbox "$(MAILBOX)" --topic "$(TOPIC)"

gmail-disconnect:  ## Stop a Gmail mailbox's watch and disable it (3.1b): TENANT=… [MAILBOX=…]
	cd backend && uv run python -m cashflow.connectors.mail.gmail_connect disconnect --tenant "$(TENANT)" $(if $(MAILBOX),--mailbox "$(MAILBOX)",)

crm-connect:  ## Connect a Salesforce org (4.0): TENANT=… DOMAIN=<my-domain>.my.salesforce.com [CURRENCY=AED for a single-currency org] (reads SF_CLIENT_ID/SF_CLIENT_SECRET from .env; DOMAIN=fake://corpus = the demo org, dev only)
	cd backend && uv run python -m cashflow.connectors.salesforce.crm_tool connect --tenant "$(TENANT)" --domain "$(DOMAIN)" $(if $(CURRENCY),--currency "$(CURRENCY)",)

crm-sync:  ## Sync a tenant's CRM now and evaluate its sales holds (4.0): TENANT=… (make up-lite first; no Temporal needed)
	cd backend && uv run python -m cashflow.connectors.salesforce.crm_tool sync --tenant "$(TENANT)"

crm-disconnect:  ## Disable a tenant's Salesforce connection(s), delete the sealed secret, release its sales holds (4.0): TENANT=…
	cd backend && uv run python -m cashflow.connectors.salesforce.crm_tool disconnect --tenant "$(TENANT)"

sf-seed:  ## Load corpus/crm/salesforce_seed.json into the real org (4.0): DOMAIN=… prints the plan; YES=1 logs in as admin in the browser and writes it
	cd backend && uv run python -m cashflow.connectors.salesforce.seed --domain "$(DOMAIN)" $(if $(YES),--yes,)

test-salesforce:  ## Connector contract tests against the real Salesforce org (SF_CONTRACT_DOMAIN / _CLIENT_ID / _CLIENT_SECRET set)
	cd backend && uv run pytest -m salesforce

corpus-crm:  ## Regenerate corpus/crm/salesforce_seed.json from master_data.json (4.0)
	uv run --no-project corpus/tools/generate_crm.py

mail-sync:  ## Sync a tenant's mailboxes now (3.1a): TENANT=rimalcrest (make up + make worker first)
	cd backend && uv run python -m cashflow.workflows.mail_sync --tenant "$(TENANT)"

intake-proof:  ## 2.3c proof: a file dropped in var/bank_drop/rimalcrest/ is loaded and matched by the schedule (make up + make demo first)
	cd backend && uv run python -m cashflow.workflows.intake_proof

llm-smoke:  ## Real model calls through the gateway: record a fixture, then check the cache (make up-lite + make demo first)
	cd backend && uv run python -m cashflow.llm.smoke $(if $(provider),--provider $(provider),)

test-int:  ## Tests against the real Compose stack (make up first)
	cd backend && uv run pytest -m "integration and not odoo and not salesforce"

temporal-test-server:  ## Download the Temporal test server once (bounded, retried); CI runs it before test-int
	$(UV) python scripts/temporal_test_server.py

keys:  ## Create the laptop JWT signing keys in var/keys/ (once; git-ignored)
	cd backend && uv run python -m cashflow.auth.keys

api: keys  ## Run the API on :8000 with auto-reload (make up first)
	cd backend && uv run uvicorn --factory cashflow.main:create_app --port 8000 --no-access-log --reload

mcp: keys  ## 4.4: the MCP server on 127.0.0.1:8001/mcp (make api too: it is the OAuth server; docs/runbooks/mcp.md)
	cd backend && uv run python -m cashflow.mcp

mcp-demo:  ## 4.4 (dev only): a viewer (vera) in the demo tenant + a second tenant othertrading, for the walkthrough's negatives (after make demo; p=... the demo password)
	cd backend && uv run python -m cashflow.demo.mcp --password "$(p)"

corpus-check:
	uv run --no-project corpus/tools/validate.py
	$(CORPUS_RUN) mypy --strict corpus/tools
	$(CORPUS_RUN) pytest -q -p no:cacheprovider --rootdir corpus/tools -o pythonpath=corpus/tools corpus/tools/tests

# AS_OF_DATE defaults to the date in CORPUS.json (a no-op); override: make corpus-repair AS_OF=2027-01-05
AS_OF ?= $(shell python -c "import json;print(json.load(open('corpus/CORPUS.json'))['as_of_date'])")
corpus-repair:
	uv run corpus/tools/rename_tenant.py
	uv run --no-project corpus/tools/redate.py --to $(AS_OF)
	uv run --no-project corpus/tools/fix_consistency.py
	uv run --no-project corpus/tools/build_master_data.py
	uv run --no-project corpus/tools/validate.py

check: lint typecheck test corpus-check schema-check

# ------------------------------------------------------------------ database migrations
ALEMBIC := cd backend && uv run alembic

db-upgrade:
	$(ALEMBIC) upgrade head

db-downgrade:
	$(ALEMBIC) downgrade base

db-revision:
	@test -n "$(m)" -a -n "$(id)" || (echo 'usage: make db-revision m="schema v1" id=0001' && exit 1)
	$(ALEMBIC) revision --autogenerate --rev-id $(id) -m "$(m)"

db-sql:
	$(ALEMBIC) upgrade head --sql

# ------------------------------------------------------------------ local Docker stack
COMPOSE := docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile core

env:
	uv run --no-project python scripts/make_env.py

up: env
	$(COMPOSE) up -d --wait

up-lite: env  ## Only Postgres + Redis + RustFS: enough for the app and the demo (lighter on 8 GB)
	$(COMPOSE) up -d --wait postgres redis s3

obs-up: env  ## Jaeger trace viewer (2.5): http://localhost:16686, OTLP on :4318 (~150 MB)
	$(COMPOSE) --profile obs up -d jaeger

obs-down:  ## Stop the trace viewer (traces are in memory: they are gone)
	$(COMPOSE) --profile obs rm -sf jaeger

down:
	$(COMPOSE) down

ps:
	$(COMPOSE) ps

logs:
	$(COMPOSE) logs -f --tail=100

reset:
	$(COMPOSE) down -v

# ------------------------------------------------------------------ events profile (5.2, ADR-033)
# Kafka (KRaft, 1 broker) + Kafka Connect with Debezium. RAM: ~1.2 GB for the two JVMs, so the
# rest of core except Postgres is stopped first. docs/runbooks/events-kafka.md
EVENTS_PROFILE := docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile core --profile events

events-up: env  ## 5.2: Postgres (logical WAL) + Kafka + Kafka Connect/Debezium; stops temporal, s3, redis for RAM
	@echo "events-up: stopping temporal, s3 and redis to free RAM (make up brings them back)"
	$(COMPOSE) stop temporal s3 redis
	$(COMPOSE) up -d --wait postgres
	@docker exec cashflow-postgres-1 psql -U postgres -tAc "SHOW wal_level" | grep -qx logical || (echo "Postgres is not on wal_level=logical: run 'make down' then 'make events-up' (one restart)" && exit 1)
	$(MAKE) db-upgrade
	MSYS_NO_PATHCONV=1 docker exec cashflow-postgres-1 sh /usr/local/bin/cashflow-create-debezium-role.sh
	$(EVENTS_PROFILE) up -d --wait kafka connect
	@echo "events profile up: Kafka on localhost:9092, Connect on http://localhost:8083. Next: make debezium-register"

events-down:  ## 5.2: stop and remove Kafka + Connect (topics stay in the kafkadata volume; the slot stays in Postgres)
	$(EVENTS_PROFILE) rm --stop --force connect kafka
	@echo "Kafka and Connect stopped. The replication slot cashflow_outbox now pins WAL (capped at 1 GB): drop it if Kafka mode is over (docs/runbooks/events-kafka.md)"

debezium-register:  ## 5.2: create or update the Debezium outbox connector from deploy/compose/debezium/cashflow-outbox.json (idempotent)
	cd backend && uv run python -m cashflow.events.kafka register

kafka-topics:  ## 5.2: the topics, partitions and replicas (a throwaway apache/kafka container)
	cd backend && uv run python -m cashflow.events.kafka topics

kafka-tail:  ## 5.2: print a topic's messages from the beginning: TOPIC=cashflow.invoice
	@test -n "$(TOPIC)" || (echo 'usage: make kafka-tail TOPIC=cashflow.invoice' && exit 1)
	cd backend && uv run python -m cashflow.events.kafka tail $(TOPIC)

events-kafka-proof:  ## 5.2 proof: a real change -> its events on Kafka exactly once; Connect stopped + restarted loses and doubles nothing; the slot's WAL stays bounded
	cd backend && uv run python -m cashflow.events.kafka_proof

kafka-consumers:  ## 5.3: the Kafka-mode consumers, one process (EVENTS_BACKEND=kafka in .env); CONSUMER=erp-writer runs one
	cd backend && uv run python -m cashflow.events.kafka_run $(if $(CONSUMER),--consumer $(CONSUMER),)

dlq-list:  ## 5.3: the messages in a consumer's dead-letter topic: CONSUMER=erp-writer
	@test -n "$(CONSUMER)" || (echo 'usage: make dlq-list CONSUMER=erp-writer' && exit 1)
	cd backend && uv run python -m cashflow.events.dlq list $(CONSUMER)

dlq-replay:  ## 5.3: re-publish one DLQ message to its original topic after a fix (audited): CONSUMER=erp-writer OFFSET=0
	@test -n "$(CONSUMER)" -a -n "$(OFFSET)" || (echo 'usage: make dlq-replay CONSUMER=erp-writer OFFSET=0' && exit 1)
	cd backend && uv run python -m cashflow.events.dlq replay $(CONSUMER) $(OFFSET)

schema-check:  ## 5.4: event schemas stay BACKWARD_TRANSITIVE vs BASE (default origin/main): breaking -> a new version + an upcaster
	cd backend && uv run python -m cashflow.events.schema_check --base $(or $(BASE),origin/main)

chaos-drill:  ## 5.5: break the Kafka road live and measure (events-up + debezium-register first): [SCENARIO=broker|poison|crash|erp|connect|backfill]
	cd backend && uv run python -m cashflow.events.chaos_drill $(if $(SCENARIO),--scenario $(SCENARIO),)

outbox-backfill:  ## 5.5: re-publish a tenant's outbox rows to Kafka after a gap (no slot / slot lost): TENANT=… SINCE=… UNTIL=… [DRY=1]
	@test -n "$(TENANT)" -a -n "$(SINCE)" -a -n "$(UNTIL)" || (echo 'usage: make outbox-backfill TENANT=rimalcrest SINCE=2026-12-02T10:00:00Z UNTIL=2026-12-02T11:00:00Z [DRY=1]' && exit 1)
	cd backend && uv run python -m cashflow.events.backfill --tenant $(TENANT) --since $(SINCE) --until $(UNTIL) $(if $(DRY),--dry-run,)

events-consumers-proof:  ## 5.3 proof: duplicate delivery, poison message, crash before/after the Postgres commit, transient retry (events-up + debezium-register first; it starts temporal and the consumers itself)
	cd backend && uv run python -m cashflow.events.kafka_consumers_proof

# ------------------------------------------------------------------ erp profile (Odoo 19)
# RAM: stop Temporal and RustFS first; Postgres + Redis + Odoo fit in 8 GB.
ERP := docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile erp

erp-up:  ## Start Odoo + its database (stops temporal and s3 to free RAM)
	$(COMPOSE) stop temporal s3
	$(ERP) up -d --wait odoo-db odoo

erp-down:  ## Stop and remove the Odoo containers (data stays in the volumes)
	$(ERP) rm --stop --force odoo odoo-db

odoo-init: env  ## Create the demo Odoo database, company, UAE chart, integration user, API keys
	$(COMPOSE) stop temporal s3
	uv run --no-project python scripts/odoo_bootstrap.py

odoo-seed:  ## Load the corpus customers + 100 invoices into Odoo (safe to run again)
	cd backend && uv run python -m cashflow.connectors.odoo.demo_seed

odoo-init-test: env  ## The same, as the separate contract-test database rimalcrest_test
	$(COMPOSE) stop temporal s3
	uv run --no-project python scripts/odoo_bootstrap.py --test
	cd backend && ODOO_DB=rimalcrest_test ODOO_ADMIN_API_KEY=$$(grep '^ODOO_TEST_ADMIN_API_KEY=' ../.env | cut -d= -f2) uv run python -m cashflow.connectors.odoo.demo_seed

test-odoo:  ## Connector contract tests against the real Odoo (make erp-up first)
	cd backend && uv run pytest -m odoo

# ------------------------------------------------------------------ production images (6.1, ADR-036)
# docs/runbooks/images.md. Tags: cashflow-backend:dev, cashflow-backend-embed:dev, cashflow-web:dev.
# Scanners run from their own images, pinned by version and digest (nothing to install).
IMAGE_TAG ?= dev
IMAGE_ARGS = --build-arg VERSION=$(IMAGE_TAG) --build-arg REVISION=$(shell git rev-parse HEAD) --build-arg CREATED=$(shell git log -1 --format=%cI)
TRIVY_IMAGE := aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb
HADOLINT_IMAGE := hadolint/hadolint:v2.15.1@sha256:32dac94127fd60b7b7e3fbfc65e1383b9b5e25c9bfd7b8536de7a539fe68a12d
# MSYS_NO_PATHCONV: Git Bash on Windows would rewrite the container paths below.
TRIVY := MSYS_NO_PATHCONV=1 docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v cashflow-trivy-cache:/root/.cache/ -v "$(CURDIR):/work:ro" -w /work $(TRIVY_IMAGE)
# The repo scan skips what is git-ignored and local-only (.env, var/ keys, installed deps, builds).
TRIVY_REPO_SKIPS := --skip-dirs .git,var,backend/.venv,backend/.mypy_cache,backend/.hypothesis,frontend/node_modules,frontend/dist --skip-files .env
APP_COMPOSE := docker compose --env-file .env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.app.yml --profile core --profile app

.PHONY: images images-connect images-keys images-scan images-smoke images-size app-up app-down

images:  ## 6.1: build the production images (backend, backend-embed, web; 6.2b: connect)
	docker build $(IMAGE_ARGS) --target runtime -t cashflow-backend:$(IMAGE_TAG) backend
	docker build $(IMAGE_ARGS) --target runtime-embed -t cashflow-backend-embed:$(IMAGE_TAG) backend
	docker build $(IMAGE_ARGS) -t cashflow-web:$(IMAGE_TAG) frontend
	$(MAKE) images-connect

images-connect:  ## 6.2b: cashflow-connect (Strimzi Kafka 4.3.2 + Debezium 3.7.1 Postgres plugin, checksums verified)
	docker build $(IMAGE_ARGS) -t cashflow-connect:$(IMAGE_TAG) deploy/connect

images-keys:  ## 6.1: the JWT key pair for the containers in var/app-keys/ (a copy of var/keys/, else a new pair), readable by uid 10001
	@mkdir -p var/app-keys
	@if [ -f var/keys/jwt.pem ] && [ -f var/keys/jwt.pub ]; then cp -f var/keys/jwt.pem var/keys/jwt.pub var/app-keys/; \
	elif [ ! -f var/app-keys/jwt.pem ]; then openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out var/app-keys/jwt.pem && openssl pkey -in var/app-keys/jwt.pem -pubout -out var/app-keys/jwt.pub; fi
	@chmod 0444 var/app-keys/jwt.pem var/app-keys/jwt.pub
	@echo "var/app-keys: jwt.pem + jwt.pub (dev only; mounted read-only at /run/secrets/cashflow)"

images-scan:  ## 6.1: hadolint both Dockerfiles; Trivy: repo misconfig + secrets, then the three images (HIGH/CRITICAL with a fix = fail)
	MSYS_NO_PATHCONV=1 docker run --rm -v "$(CURDIR):/work:ro" -w /work $(HADOLINT_IMAGE) hadolint --config .hadolint.yaml backend/Dockerfile frontend/Dockerfile deploy/connect/Dockerfile
	$(TRIVY) fs --config trivy.yaml --scanners misconfig,secret $(TRIVY_REPO_SKIPS) .
	$(TRIVY) image --config trivy.yaml --scanners vuln,secret cashflow-backend:$(IMAGE_TAG)
	$(TRIVY) image --config trivy.yaml --scanners vuln,secret cashflow-backend-embed:$(IMAGE_TAG)
	$(TRIVY) image --config trivy.yaml --scanners vuln,secret cashflow-web:$(IMAGE_TAG)
	$(TRIVY) image --config trivy.yaml --scanners vuln,secret cashflow-connect:$(IMAGE_TAG)

images-smoke: env images-keys  ## 6.1 proof: image checks + the app stack from the images (make images first; stops what it started)
	uv run --no-project python scripts/images_smoke.py

images-size:  ## 6.1: the three images' sizes (uncompressed as stored by Docker)
	docker image ls --format "table {{.Repository}}:{{.Tag}}\t{{.Size}}" | grep -E "REPOSITORY|cashflow-(backend|backend-embed|web|connect):$(IMAGE_TAG)"

app-up: env images-keys  ## 6.1: core + migrations + api + worker-workflows + web from the images: http://localhost:8080
	$(APP_COMPOSE) up -d --wait --wait-timeout 300 postgres redis temporal s3
	$(APP_COMPOSE) run --rm --no-deps migrate
	$(APP_COMPOSE) up -d --wait --wait-timeout 300 api worker-workflows web
	@echo "web: http://localhost:8080 (make app-down stops the app services; make down stops core)"

app-down:  ## 6.1: stop and remove the app containers (core keeps running)
	$(APP_COMPOSE) --profile app-embed rm --stop --force api worker-workflows web worker-agents migrate

# ------------------------------------------------------------------ Kubernetes on k3d (6.2a, ADR-037)
# docs/runbooks/k3d.md. Tools are downloaded into var/tools/ and checked against their official
# SHA-256 (make k8s-tools); nothing is installed system-wide. RAM: the whole core stack on k3d
# needs ~4.5 GB: stop Compose first (make down) and give WSL memory=5GB (.wslconfig).
K3D := uv run --no-project python scripts/k3d.py
# 6.4: which image policy k3d runs: k3d (local builds allowed by exact name) | registry (only our
# signed images from the local registry: the production rules).
POLICY ?= k3d

.PHONY: images-app k8s-tools helm-check k3d-up k3d-down k3d-images k3d-tls k3d-secrets k3d-deps k3d-install k3d-test k3d-proof k3d-core

images-app:  ## 6.2a: build only the images the k3d core stack runs (backend + web, no embed)
	docker build $(IMAGE_ARGS) --target runtime -t cashflow-backend:$(IMAGE_TAG) backend
	docker build $(IMAGE_ARGS) -t cashflow-web:$(IMAGE_TAG) frontend

k8s-tools:  ## 6.2a: helm 4.3.2, kubectl 1.37.2, k3d 5.9.0, kubeconform 0.8.0, helm-unittest 1.2.1 into var/tools/ (checksums verified)
	uv run --no-project python scripts/k8s_tools.py

helm-check: k8s-tools  ## 6.2a (offline, no cluster): helm lint + helm-unittest + kubeconform (Kubernetes 1.37.2) of every chart and values file
	uv run --no-project --with pyyaml==6.0.3 --with lupa==2.8 python scripts/k3d.py check

k3d-up: k8s-tools  ## 6.2a: the k3d cluster (1 server + 1 agent, k3s v1.37.2 by digest) + namespaces with Pod Security labels (REGISTRY=1: pull from the local registry, 6.4)
	$(K3D) up $(if $(REGISTRY),--registry,)

k3d-down:  ## 6.2a: delete the k3d cluster (all its data)
	$(K3D) down

k3d-images:  ## 6.2a: build backend + web and import them into the cluster (NO_BUILD=1: import only; EVENTS=1: + cashflow-connect)
	$(K3D) images $(if $(NO_BUILD),--no-build,) $(if $(EVENTS),--events,)

k3d-tls:  ## 6.2a: a local CA + certificate for cashflow.localhost in var/k3d-tls/ (never committed) and the cashflow-tls Secret
	$(K3D) tls

k3d-secrets: env  ## 6.2a: the Secrets the charts reference, built from .env + the dev JWT keys at run time (never written to the repo)
	$(K3D) secrets

k3d-deps:  ## 6.2a: Kyverno + image policies (6.4), CloudNativePG operator, platform-dev (Postgres 18 + pgvector, Redis, RustFS), Temporal 1.32.2, in order (POLICY=registry: signed images only)
	$(K3D) deps --policy $(POLICY)

k3d-install:  ## 6.2a: the app chart (migrations hook first) with values-k3d.yaml: https://cashflow.localhost:8443 (VALUES=extra values file, 6.4)
	$(K3D) install $(if $(VALUES),--values $(VALUES),)

k3d-test:  ## 6.2a: helm test (api, web + /api proxy, Temporal pollers, migrations at head), then the test pods are removed
	$(K3D) test

k3d-proof:  ## 6.2a proof: install, helm test, pod loss, NetworkPolicy, PSA, zero-downtime upgrade, RAM vs budget, uninstall (scripts/k3d_proof.py)
	uv run --no-project python scripts/k3d_proof.py

k3d-core: k3d-up k3d-images k3d-tls k3d-secrets k3d-deps k3d-install k3d-test  ## 6.2a: everything above in order, from nothing to a tested install

# ------------------------------------------------------------------ Kafka on k3d (6.2b, ADR-038)
# docs/runbooks/k3d-events.md. Strimzi 1.3.1 + Kafka 4.3.2 (KRaft, TLS + SCRAM, ACLs), Kafka
# Connect with our Debezium image, the app in Kafka mode. RAM: k3d core + events with
# worker-agents at 0 ~4.5 GB of pods: nothing else running (make down; WSL memory=5GB).
.PHONY: k3d-deps-events k3d-kafka k3d-install-events k3d-cdc k3d-events k3d-events-proof

k3d-deps-events:  ## 6.2b: k3d-deps with Postgres's Debezium login (CNPG managed role) + the kafka namespace's road to Postgres
	$(K3D) deps --events --policy $(POLICY)

k3d-kafka:  ## 6.2b: Strimzi operator 1.3.1 + Kafka (1 KRaft node, TLS + SCRAM), topics, users; the cluster CA to the app namespace
	$(K3D) kafka

k3d-install-events:  ## 6.2b: the app chart in Kafka mode (one Deployment + Kafka user per consumer; worker-agents 0)
	$(K3D) install --events

k3d-cdc:  ## 6.2b: Kafka Connect (cashflow-connect) + the outbox connector + the watchdog; waits for RUNNING
	$(K3D) cdc

k3d-events: k8s-tools  ## 6.2b: from nothing to the whole event road on k3d, in order (each step bounded)
	$(K3D) up
	$(K3D) images --events $(if $(NO_BUILD),--no-build,)
	$(K3D) tls
	$(MAKE) k3d-secrets
	$(K3D) deps --events --policy $(POLICY)
	$(K3D) kafka
	$(K3D) install --events
	$(K3D) cdc
	$(K3D) test

k3d-events-proof:  ## 6.2b proof: outbox -> Debezium -> Kafka -> consumers exactly once, duplicate, poison -> DLQ, broker kill, ACLs, no plaintext, RAM (scripts/k3d_events_proof.py)
	uv run --no-project python scripts/k3d_events_proof.py

# ------------------------------------------------------------------ GitOps: Argo CD on k3d (6.3, ADR-039)
# docs/runbooks/argocd.md. Argo CD v3.6.2 (chart argo-cd 10.18.3, SHA-256 pinned) syncs the
# app-of-apps in deploy/argocd/ from Git: namespaces -> operators -> platform-dev -> Temporal
# -> (Kafka) -> the app. The old Helm path (k3d-deps, k3d-install) keeps working; use one or
# the other on a cluster (make k3d-down between them). RAM: k3d core + Argo CD ~4 GB of pods.
#   ARGOCD_GIT=github (default: the deploy key, make argocd-repo-key first) | incluster (CI)
#   ARGOCD_REPO_URL=...  (default: origin as an SSH URL)   ARGOCD_REVISION=main   KAFKA=1
ARGOCD := uv run --no-project --with pyyaml==6.0.3 python scripts/argocd.py
ARGOCD_GIT ?= github
ARGOCD_REVISION ?= main
ARGOCD_ARGS = --git $(ARGOCD_GIT) --revision $(ARGOCD_REVISION) $(if $(ARGOCD_REPO_URL),--repo-url $(ARGOCD_REPO_URL),) $(if $(KAFKA),--kafka,)

.PHONY: k3d-argocd argocd-deploy argocd-status argocd-diagnose argocd-ui argocd-proof argocd-repo-key argocd-repo-key-revoke

k3d-argocd: k8s-tools  ## 6.3: from nothing to every Argo CD Application Synced + Healthy (NO_BUILD=1, KAFKA=1, ARGOCD_GIT=incluster)
	$(K3D) up
	$(K3D) images $(if $(KAFKA),--events,) $(if $(NO_BUILD),--no-build,)
	$(K3D) tls
	$(MAKE) k3d-secrets
	$(ARGOCD) deploy $(ARGOCD_ARGS)

argocd-deploy:  ## 6.3: only Argo CD + the repository Secret + the root Application, then wait (cluster, images and Secrets already there)
	$(ARGOCD) deploy $(ARGOCD_ARGS)

argocd-status:  ## 6.3: every Application: wave, sync, health, revision, last operation
	$(ARGOCD) status

argocd-diagnose:  ## 6.3: every Application not Synced + Healthy: conditions, last operation, its resources that aren't, a server-side diff naming the field
	$(ARGOCD) diagnose

argocd-ui:  ## 6.3: the admin password + https://localhost:8444 (a port-forward for 60 minutes; Ctrl+C stops it)
	$(ARGOCD) ui

argocd-proof:  ## 6.3 proof: waves, Git change -> cluster, selfHeal, prune, bad change -> Degraded + old pods serve, RAM (scripts/argocd_proof.py)
	uv run --no-project --with pyyaml==6.0.3 python scripts/argocd_proof.py --git $(ARGOCD_GIT) $(if $(KAFKA),--kafka,) $(if $(STEPS),--steps $(STEPS),) $(if $(ONLY),--only $(ONLY),)

argocd-repo-key:  ## 6.3: an ed25519 deploy key in var/argocd/ + the gh command to register it read-only + the repository Secret
	$(ARGOCD) repo-key $(if $(ARGOCD_REPO_URL),--repo-url $(ARGOCD_REPO_URL),)

argocd-repo-key-revoke:  ## 6.3: print the commands that remove the deploy key (GitHub, the cluster, the local files)
	$(ARGOCD) repo-key-revoke $(if $(ARGOCD_REPO_URL),--repo-url $(ARGOCD_REPO_URL),)

# ------------------------------------------------------------------ supply chain (6.4, ADR-040)
# docs/runbooks/supply-chain.md. Our four images pushed to a local registry (registry:3.1.2 by
# digest, k3d-managed), a CycloneDX SBOM each (Trivy), a SLSA v1 provenance (CI only), signed
# and attested with OUR cosign key (GitHub secret; no public transparency log), verified;
# Kyverno admits only them. CI job `supply-chain` runs it all; the laptop can run the cluster
# side with images CI signed, or verify any image by hand.
SUPPLY := uv run --no-project python scripts/supply_chain.py

.PHONY: supply-chain-diagnose signing-keygen k3d-kyverno supply-chain-registry supply-chain-push supply-chain-provenance supply-chain-sign supply-chain-verify supply-chain-values supply-chain-proof

signing-keygen: k8s-tools  ## 6.4: a new cosign key pair in var/signing/ + the gh secret commands + the public key into deploy/signing/ and the policy (refuses to overwrite; FORCE=1 rotates)
	uv run --no-project python scripts/signing_keygen.py $(if $(FORCE),--force,)

k3d-kyverno:  ## 6.4: Kyverno 1.20 + the image policies only (POLICY=k3d | registry)
	$(K3D) kyverno --policy $(POLICY)

supply-chain-registry: k8s-tools  ## 6.4: the local registry k3d-cashflow-registry (127.0.0.1:5000), before `make k3d-up REGISTRY=1`
	$(SUPPLY) registry-up

supply-chain-push:  ## 6.4: push the built images; digests read back from the registry -> var/supply-chain/images.json
	$(SUPPLY) push $(if $(TAG),--tag $(TAG),)

supply-chain-provenance:  ## 6.4: SLSA v1 provenance per image (inside GitHub Actions only)
	$(SUPPLY) provenance

supply-chain-sign:  ## 6.4: cosign sign + attest (SBOM, provenance) by digest with COSIGN_PRIVATE_KEY / COSIGN_PASSWORD
	$(SUPPLY) sign

supply-chain-verify:  ## 6.4: cosign verify + verify-attestation against deploy/signing/cosign.pub, predicates checked
	$(SUPPLY) verify

supply-chain-values:  ## 6.4: var/supply-chain/cashflow-images.yaml: the app chart's images by signed digest
	$(SUPPLY) values

supply-chain-diagnose:  ## 6.4: per pushed image, the registry's referrers and `cosign tree` (CI failure dump)
	$(SUPPLY) diagnose

supply-chain-proof:  ## 6.4 proof: signed images admitted; unsigned, other key, no SBOM, non-allowlisted, tag refused; RAM (scripts/supply_chain_proof.py)
	uv run --no-project python scripts/supply_chain_proof.py $(if $(ONLY),--only $(ONLY),)

# ------------------------------------------------------------------ AWS (6.5, ADR-041; eu-north-1 for this account)
# docs/runbooks/aws.md. Terraform under infra/aws: bootstrap (once, kept), envs/demo (per
# session, destroyed after), envs/judge (the always-on competition box). Tools from
# `make infra-tools` (checksums). Nothing is created without CONFIRM=yes-i-accept-charges, and
# every apply is of a plan printed first. The laptop has NO AWS credentials: the aws-* targets
# that call AWS run where credentials are short-lived (AWS CloudShell: scripts/cloudshell_bootstrap.sh;
# GitHub Actions: .github/workflows/aws-apply.yml). On the laptop: tf-check and aws-cost only.
AWS_INFRA := uv run --no-project python scripts/aws_infra.py
HOURS ?= 6

.PHONY: infra-tools tf-check aws-cost aws-bootstrap aws-demo-up aws-demo-down aws-judge-up aws-judge-down aws-cost-check

infra-tools:  ## 6.5: terraform 1.17.2, tflint 0.66.0 + AWS ruleset 0.50.0, trivy 0.76.2 into var/tools/ (checksums verified)
	uv run --no-project python scripts/infra_tools.py

tf-check: infra-tools  ## 6.5 (offline, what CI runs): trivy config, terraform fmt / init -backend=false / validate, tflint, the judge's cloud-init rendered
	uv run --no-project --with pyyaml==6.0.3 python scripts/aws_infra.py check

aws-cost:  ## 6.5: the expected costs (bootstrap per month, demo per hour and per session, judge until 6 May 2027); HOURS=6
	$(AWS_INFRA) estimate --hours $(HOURS)

aws-bootstrap: infra-tools  ## 6.5: once per account: state bucket, KMS keys, ECR, budgets, GitHub OIDC roles (CONFIRM=yes-i-accept-charges)
	$(AWS_INFRA) up --env bootstrap --confirm "$(CONFIRM)"

aws-demo-up: infra-tools  ## 6.5: the demo env for one session (CONFIRM=yes-i-accept-charges, HOURS=6, CIDR=<your ip>/32 optional)
	$(AWS_INFRA) up --env demo --confirm "$(CONFIRM)" --hours $(HOURS) $(if $(CIDR),--cidr $(CIDR),)

aws-demo-down: infra-tools  ## 6.5: destroy the demo env (asks; CONFIRM=yes-destroy skips the question), then run aws-cost-check
	$(AWS_INFRA) down --env demo --confirm "$(CONFIRM)"

aws-judge-up: infra-tools  ## 6.5: the judge box, only when approved (CONFIRM=yes-i-accept-charges)
	$(AWS_INFRA) up --env judge --confirm "$(CONFIRM)"

aws-judge-down: infra-tools  ## 6.5: destroy the judge box (asks; CONFIRM=yes-destroy skips the question)
	$(AWS_INFRA) down --env judge --confirm "$(CONFIRM)"

aws-cost-check:  ## 6.5 (read-only; CloudShell or CI): everything billable in the account, ours and other projects; JUDGE=1 when the judge box should be up
	$(AWS_INFRA) cost-check $(if $(JUDGE),--judge-expected,)
