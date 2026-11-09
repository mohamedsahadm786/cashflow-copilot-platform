# Cashflow Copilot: developer commands. Run `make help` to list them.
# Targets are added phase by phase; every target here works today.

UV := uv run --project backend

.PHONY: help install hooks lint format typecheck test check

help:  ## List the available commands
	@echo "install    Create backend/.venv with all dev tools"
	@echo "hooks      Install the git pre-commit hooks"
	@echo "lint       ruff lint + format check"
	@echo "format     Auto-fix lint issues and format the code"
	@echo "typecheck  mypy (strict)"
	@echo "test       Unit tests"
	@echo "check      lint + typecheck + test (what CI runs)"

install:  ## Create the virtual environment from the lockfile
	uv sync --project backend --frozen

hooks: install  ## Install the pre-commit hooks into .git
	$(UV) pre-commit install

lint:
	$(UV) ruff check backend
	$(UV) ruff format --check backend

format:
	$(UV) ruff check --fix backend
	$(UV) ruff format backend

typecheck:
	cd backend && uv run mypy

test:
	cd backend && uv run pytest

check: lint typecheck test
