# Runbook: the MCP server (phase 4.4)

Cashflow Copilot as an **MCP server**: an AI assistant (Claude Code today) reads the
receivables and asks for reminders **as a signed-in person**, with that person's role, in that
person's company only. Design: ADR-030; BLUEPRINT §2.1, §11.2, §12.5. **Not checked live yet**
(written 1 Dec 2026; the first walkthrough, `docs/demo/WALKTHROUGH_4.4.md`, updates it).
$0: nothing here calls a model.

## 1. What runs where
| Process | Port | Role |
|---|---|---|
| `make api` | 8000 | the **OAuth authorization server** (`/.well-known/oauth-authorization-server`, `/api/v1/oauth/*`) and the normal API |
| `make web` | 5173 | the **consent screen** (`/oauth/consent`) |
| `make mcp` | 8001 | the **MCP server** (`/mcp`, and `/.well-known/oauth-protected-resource/mcp`) |

`make up-lite` (Postgres + Redis + RustFS) is enough: no Temporal, no workers (they are needed
only for `propose_reminder`'s request to become a draft). RAM: the MCP process is one more
Python process (~100 MB); stop it when not in use.

Settings (`.env`, defaults in `.env.example`): `MCP_RESOURCE_URL` (the token audience), `MCP_AUTH_ISSUER`,
`MCP_HOST` / `MCP_PORT`, `MCP_ALLOWED_ORIGINS`, `MCP_OAUTH_CLIENTS`, `RATE_LIMIT_MCP_PER_MINUTE`,
and **`SSO_FLOW_KEY`** (it also seals the consent request; without it the authorization
endpoints answer 404). In prod both URLs must be https.

## 2. Connect Claude Code
```powershell
claude mcp add --transport http --client-id cashflow-claude-code --callback-port 8721 cashflow http://localhost:8001/mcp
```
Then, in Claude Code, `/mcp` → `cashflow` → Authenticate (or `claude mcp login cashflow`). The
browser opens our consent screen; sign in as the person whose access the assistant gets
(the sign-in form is on the consent screen; password or SSO, you come back to the same
request: fixed 2 Dec 2026, it used to land on the Dashboard); **Allow**. "Clear authentication" in `/mcp` (or `claude mcp logout cashflow`) forgets the
tokens; to end the access on our side, sign out of the web app (it revokes the user's grants).

## 3. Answers and what they mean
| Where | Answer | Why | What to do |
|---|---|---|---|
| `/mcp` | 401 `WWW-Authenticate: Bearer resource_metadata=…, scope=…` | no token: the start of the OAuth dance | nothing (the client follows it) |
| `/mcp` | 401 `error="invalid_token"` | expired, another audience (an API token), revoked grant, role changed, user disabled | re-authenticate in `/mcp` |
| `/mcp` | 403 `insufficient_scope` | a propose call with a token that has only `mcp:read` | authenticate again and Allow `mcp:propose` |
| `/mcp` | 403 Origin not allowed | a browser page on another origin (DNS rebinding) | add the origin to `MCP_ALLOWED_ORIGINS` only if it is ours |
| `/mcp` | 405 | GET/DELETE: no server stream, no sessions | nothing |
| `/mcp` | 429 + `Retry-After` | A6: 60 requests/min per user + client | wait |
| `/oauth/authorize` | 400 page | unknown client or a redirect URI that isn't the registered one exactly | fix `--client-id` / `--callback-port` (8721) |
| client callback | `?error=invalid_request` | PKCE not S256, a bad challenge | the client's bug |
| client callback | `?error=invalid_target` | `resource` missing or not `MCP_RESOURCE_URL` | the URL given to `claude mcp add` must be exactly `MCP_RESOURCE_URL` |
| client callback | `?error=access_denied` | the person pressed Deny | — |
| `/oauth/token` | 400 `invalid_grant` | code used twice, older than 60 s, wrong verifier / redirect / client; a refresh token used twice (the grant is then revoked) | authenticate again; a replay is a security signal: look at the audit |

**A collection case in a tool answer** (`customer_overview`, `find_invoice`,
`collection_cases`; Demo 4, 2 Dec 2026): `last_step` = the last reminder step handled
(`number`, `name`, `status` sent / rejected / skipped / blocked / failed / call_task_opened,
`sent_on`); `next_action` = what comes next (`kind` `send_step_N` · `approve_step_N` (a draft
waits for a person) · `call_customer` (+45 days: a controller task, no email) · `resume`
(paused) · `none` (ended), a `label`, the date `on`); `stop_reason` for an ended case. Never
read `next_action.on` alone: "call_customer on 2026-11-30" after "3 final_notice sent
2026-11-15" means the final notice went out, the call is next.

## 4. The audit trail
`mcp.consent_granted` / `mcp.consent_denied` (client, redirect host, scopes), `mcp.authorized`
(the code was exchanged), `mcp.grant_revoked {reason}` (`reuse`, `code_replay`, `logout`,
`role_changed`, `user_disabled`, `client_revoked`), `mcp.tool_called` (tool, outcome
`ok` / `refused` / `bad_argument`, argument **sizes**, result bytes, duration, client id),
`collection_case.reminder_requested` (a propose that reached a case). Screen: **Audit**.

## 5. Add another client (e.g. Claude Desktop, MCP Inspector)
Append `client_id=exact_redirect_uri` to `MCP_OAUTH_CLIENTS` (https, or http on
localhost/127.0.0.1; no query, no fragment), restart the API. A browser-based client also
needs its origin in `MCP_ALLOWED_ORIGINS`. Client ID Metadata Documents and Dynamic Client
Registration are not built (ADR-030).

## 6. Things to know
- The tools see **only what the signed-in person's role allows** (a viewer can read, not
  propose) and only their tenant. There is no "admin" tool.
- `propose_reminder` never sends: at best it wakes the case (`requested`); with no workers
  running nothing happens until `make worker` + `make events` (or `make collections-scan`).
- `days_overdue` and the aging buckets use the UAE date of the MCP process's clock.
- Customer names may show `[U+202E]`-style markers: a hidden direction or zero-width character
  was in the stored name (shown, never obeyed).
