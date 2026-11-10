# Cashflow Copilot: developer commands. Run `make help` to list them.
# Targets are added phase by phase; every target here works today.

UV := uv run --project backend
RUFF := $(UV) ruff
RUFF_CFG := --config backend/pyproject.toml
# Corpus tools are stand-alone scripts with their own dependencies (no backend venv).
CORPUS_RUN := uv run --no-project --with pypdf==6.* --with mypy==2.4.1 --with pytest==9.2.0

.PHONY: help install hooks lint format typecheck test corpus-check corpus-repair check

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

test:
	cd backend && uv run pytest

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
