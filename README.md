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

## Demo 1 (milestone M1)
A bank file is read, each payment is matched to its invoices by rules, the safe ones are applied at once, the rest wait for the right person (amount limits, two people above AED 25,000, nobody approves their own work), and every step is in a tamper-evident audit log.

```bash
make up-lite                # Postgres, Redis, RustFS (no Temporal needed yet)
make demo p=Demo-Rimalcrest-2026       # empty the dev DB, load Rimalcrest: 100 invoices, 13 bank files, matched
make api                    # terminal 2: the API on :8000
make web                    # terminal 3: the app on http://localhost:5173
```
Sign in as `priya@rimalcrest-distribution.example.com` (analyst) or `omar@rimalcrest-distribution.example.com` (controller), company code `rimalcrest`. The 2-minute script: [`docs/demo/DEMO_M1.md`](docs/demo/DEMO_M1.md). Screens: [`docs/screenshots/`](docs/screenshots/).

| On the 39 corpus payments | Result |
|---|---|
| Rule suggestions | 29, of which **0 wrong** (`make eval-cash`) |
| Applied automatically (confidence ≥ 0.98) | 12 |
| Waiting for a person / unmatched (a task) | 17 / 10 |
