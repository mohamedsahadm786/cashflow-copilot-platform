# Cashflow Copilot (platform)

[![ci](https://github.com/mohamedsahadm786/cashflow-copilot-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/mohamedsahadm786/cashflow-copilot-platform/actions/workflows/ci.yml)

Receivables and cash application for UAE mid-market companies, built on the UAE e-invoicing mandate. AI agents do the first pass; humans approve every action.

**Private source repository.** The public showcase is [cashflow-copilot](https://github.com/mohamedsahadm786/cashflow-copilot).

## Start here
| Want to… | Read |
|---|---|
| Resume work / see where we are | [`START_HERE.md`](START_HERE.md) → [`CHECKPOINT.md`](CHECKPOINT.md) |
| Understand the design | [`systemdesign.md`](systemdesign.md) (map) · [`docs/BLUEPRINT.md`](docs/BLUEPRINT.md) (spec) · [`docs/DECISIONS.md`](docs/DECISIONS.md) (ADRs) |
| Build the next phase | [`docs/BUILD_GUIDE.md`](docs/BUILD_GUIDE.md) · [`docs/BUILD_PLAN.md`](docs/BUILD_PLAN.md) |
| See how it was built | [`docs/BUILD_LOG.md`](docs/BUILD_LOG.md) |

## Quickstart (developer laptop)
Needs: uv, make, Docker.
```bash
make hooks    # create backend/.venv and install the pre-commit hooks
make check    # lint + type check + tests (the same checks CI runs)
make help     # all commands
```
