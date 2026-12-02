# Runbook: LLM providers (Anthropic direct, OpenRouter) and the global primary

Design: ADR-007 (tiers), ADR-031 (OpenRouter), BLUEPRINT §13.3. Written 2 Dec 2026, after
the first live OpenRouter run (the 4.1 collections recording).

## 1. What the switch does
| Setting (`.env`) | Values | Effect |
|---|---|---|
| `ANTHROPIC_API_KEY` | key or empty | empty = no direct Anthropic adapter |
| `OPENROUTER_API_KEY` | key or empty | empty = no OpenRouter adapter |
| `LLM_GLOBAL_PRIMARY` | `anthropic` (default, also when empty) or `openrouter` | which provider a **`global`** tenant's call tries first |

- `anthropic` → order `anthropic`, `openai`, `openrouter`; `openrouter` → `openrouter`, `anthropic`, `openai`. A provider without a key is skipped. A retryable failure (timeout, 429, 5xx after 2 SDK retries) moves to the next one **in the global tier**; a 400/401/402/403, a refusal or a cut-off answer does not.
- **`uae_managed` / `uae_selfhosted` tenants are never affected**: OpenRouter isn't in their tiers, and the catalog refuses to start if someone lists it there.
- Every OpenRouter request is pinned to Anthropic (`only: ["anthropic"]`, no fallbacks, `data_collection: "deny"`, `require_parameters: true`). Nothing to configure.
- Restart the process (API, `make agents`) after changing `.env`: settings are read at start.

## 2. Switch the primary
- **For the whole laptop stack:** set `LLM_GLOBAL_PRIMARY=openrouter` in `.env`, restart the API and the worker-agents process. Back: empty it (or `anthropic`) and restart.
- **For one command only** (how the 4.1 eval was recorded; `.env` stays unchanged):
  - Git Bash: `LLM_GLOBAL_PRIMARY=openrouter make collections-record`
  - PowerShell: `$env:LLM_GLOBAL_PRIMARY = 'openrouter'; make collections-record; Remove-Item Env:LLM_GLOBAL_PRIMARY`
- The other eval recorders (`run_classify.py`, `run_extract.py`, …) use the catalog order unless they pass `global_primary` to `offline_gateway` (only `run_collections.py` does today). Without Anthropic credit, record them with the primary passed the same way first.
- How to tell which provider answered: `llm_usage.provider` (`anthropic` / `openrouter`), the `chat {model}` span's `gen_ai.provider.name`, or the recording file's `answer.provider`.

## 3. Check OpenRouter spend
| Where | What |
|---|---|
| `llm_usage.cost_usd` (rows with `provider = 'openrouter'`) | OpenRouter's own charge per call (`usage.cost`), not an estimate |
| An eval run's `cost_usd_this_run` | the same, summed over the run (from the in-memory usage rows) |
| https://openrouter.ai/activity (logged in) | per-call log: model, provider (must say **Anthropic**), tokens, cost |
| `GET https://openrouter.ai/api/v1/key` with the key as a Bearer token | `usage`, `usage_daily`, `limit_remaining` (the dashboard figure; it lags a few minutes) |

Never paste the key into a command line that gets logged or into a file: read it from `.env`
in a script, print only the numbers.

**Money:** the per-token prices are Anthropic's (OpenRouter adds no markup), plus a **5.5% fee
($0.80 minimum) when buying credits**. Set a credit limit on the key in the OpenRouter
dashboard as a second cap above the eval runners' own (`BUDGET_USD`).

## 4. When it fails
| Symptom | Cause | Do |
|---|---|---|
| `ProviderError openrouter HTTP 402` | no credit (or the key's limit) | top up / raise the key's limit; the call is **not** retried (by design) |
| `HTTP 404` / `HTTP 503` (no endpoint) | the routing pin found no Anthropic endpoint: Anthropic down for that model, or the account's privacy settings exclude it (e.g. account-wide ZDR for Anthropic) | check https://status.anthropic.com and the account's privacy settings; don't loosen the pin |
| `answered by '…', not anthropic` | OpenRouter routed elsewhere despite the pin | stop, record it in the ADR log; the answer was not used |
| `HTTP 401` | wrong or revoked key | fix `.env` |
| A recording run stops with `model calls failed while recording` | a provider error during record | read the reason; nothing half-recorded is trusted |
