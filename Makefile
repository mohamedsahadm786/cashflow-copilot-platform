# Cashflow Copilot: developer commands. Run `make help` to list them.
# Targets are added phase by phase; every target here works today.

UV := uv run --project backend
RUFF := $(UV) ruff
RUFF_CFG := --config backend/pyproject.toml
# Corpus tools are stand-alone scripts with their own dependencies (no backend venv).
CORPUS_RUN := uv run --no-project --with pypdf==6.* --with mypy==2.4.1 --with pytest==9.2.0

.PHONY: help install hooks lint format typecheck test test-int keys api db-upgrade db-downgrade db-revision db-sql corpus-check corpus-repair check env up down ps logs reset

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
	@echo "test-int   Integration tests against the Docker stack (make up first)"
	@echo "api        Run the API on http://localhost:8000 (make up first)"
	@echo "db-upgrade / db-downgrade   Apply / undo all migrations on the dev DB"
	@echo "db-revision m=\"...\" id=0002   Generate a migration from the models"
	@echo "db-sql     Print the SQL that db-upgrade would run (for review)"
	@echo "env        Create .env with random local secrets (once)"
	@echo "up / down  Start / stop the core Docker profile (Postgres, Redis, Temporal, S3)"
	@echo "ps / logs  Container status / follow logs"
	@echo "reset      Stop and DELETE the local Docker data volumes"

install:  ## Create the virtual environment from the lockfile
	uv sync --project backend --frozen

hooks: install  ## Install the pre-commit hooks into .git
	$(UV) pre-commit install

lint:
	$(RUFF) check backend
	$(RUFF) format --check backend
	$(RUFF) check $(RUFF_CFG) corpus/tools
	$(RUFF) format --check $(RUFF_CFG) corpus/tools

format:
	$(RUFF) check --fix backend
	$(RUFF) format backend
	$(RUFF) check --fix $(RUFF_CFG) corpus/tools
	$(RUFF) format $(RUFF_CFG) corpus/tools

typecheck:
	cd backend && uv run mypy

test:  ## Unit + API tests (no Docker needed)
	cd backend && uv run pytest -m "not integration"

test-int:  ## Tests against the real Compose stack (make up first)
	cd backend && uv run pytest -m integration

keys:  ## Create the laptop JWT signing keys in var/keys/ (once; git-ignored)
	cd backend && uv run python -m cashflow.auth.keys

api: keys  ## Run the API on :8000 with auto-reload (make up first)
	cd backend && uv run uvicorn --factory cashflow.main:create_app --port 8000 --no-access-log --reload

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

check: lint typecheck test corpus-check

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

down:
	$(COMPOSE) down

ps:
	$(COMPOSE) ps

logs:
	$(COMPOSE) logs -f --tail=100

reset:
	$(COMPOSE) down -v
