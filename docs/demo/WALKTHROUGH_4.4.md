# Walkthrough 4.4: Claude Code asks Cashflow Copilot over MCP — notes for the live run

**Status:** written with the build (1 Dec 2026); **rehearsed live on 2 Dec 2026** (Demo 4
walkthrough). Findings, fixed on `fix/demo4-findings`:
- **The consent redirect (the big one):** signed out, the consent page's failed refresh made
  the session listener jump to `/login`, and sign-in landed on the **Dashboard**: the
  `?request=` was lost and the user had to start `/mcp` → Authenticate again (the
  workaround). Fixed: the consent page keeps its own sign-in form, every sign-in (password
  or SSO) returns to the page that sent you there (`?next=`, our own pages only). The
  walkthrough now passes **without the workaround**.
- **Tool answers name the next action:** `customer_overview` / `collection_cases` said only
  "next action 2026-11-30", and Claude claimed "the final notice is late" though it had
  been sent. They now return `last_step` (e.g. 3 final_notice **sent** 2026-11-15),
  `next_action` (e.g. `call_customer` on 2026-11-30, with a label) and `stop_reason`. **$0** in our system (no model call; the
questions themselves use the user's own Claude Code session).

**The story:** Omar Haddad (controller at Rimalcrest) connects Claude Code to Cashflow Copilot.
Claude Code finds our authorization server by itself, Omar signs in and allows it on our
consent screen, and then asks, in plain words, "What's overdue for TechMart?" and "What does
Al Noor owe us?". Claude answers from our ledger, as Omar, in Rimalcrest only. Then the two
negatives: a viewer can read but not propose, and another company's customer is invisible.

## Expected values (checked against the corpus, 1 Dec 2026)
"Today" is the UAE date of the run (the values below are for **Wed 2 Dec 2026**; days grow by
one a day). `make demo` also applies the bank payments the matcher is sure of, so a few
invoices may already be **paid**: compare with the **Invoices** page (it is the truth), these
are the two bounds.

**TechMart Electronics LLC** (code `techmart`, `corpus/master_data.json`; 14 invoices in
`corpus/odoo_seeds/invoices.json`):

| Invoice | Open (AED) | Due | Days overdue on 2 Dec | Bucket | A payment in the corpus bank files? |
|---|---|---|---|---|---|
| INV-2026-0011 | 91,226.00 | 12 Aug | 112 | 90+ | yes (7 Nov, with 0010) |
| INV-2026-0005 | 191,799.00 | 20 Aug | 104 | 90+ | no |
| INV-2026-0010 | 179,082.00 | 18 Sep | 75 | 61-90 | yes (7 Nov, with 0011) |
| INV-2026-0006 | 93,351.00 | 29 Sep | 64 | 61-90 | no |
| INV-2026-0008 | 42,387.00 | 29 Sep | 64 | 61-90 | yes (4 Nov) |
| INV-2026-0012 | 108,243.00 | 2 Oct | 61 | 61-90 | yes (10 Nov, with 0013) |
| INV-2026-0002 | 114,756.00 | 10 Oct | 53 | 31-60 | no |
| INV-2026-0014 | 191,757.00 | 12 Oct | 51 | 31-60 | no |
| INV-2026-0009 | 68,784.00 | 23 Oct | 40 | 31-60 | no |
| INV-2026-0013 | 69,369.00 | 1 Nov | 31 | 31-60 | yes (10 Nov, with 0012) |
| INV-2026-0001 | 34,392.00 | 7 Nov | 25 | 1-30 | no |
| INV-2026-0007 | 153,972.00 | 1 Dec | 1 | 1-30 | no |
| INV-2026-0004 / 0003 | 103,176.00 / 167,520.00 | 18 Dec / 4 Jan | not due | current | no |

- **No payment applied:** 12 overdue = **AED 1,339,118.00**; 14 open = AED 1,609,814.00.
- **All five paid** (0008, 0010, 0011, 0012, 0013 matched): 7 overdue = **AED 848,811.00**;
  9 open = AED 1,119,507.00. The real answer is one of these or in between.

**Al Noor Medical Supplies** (code `alnoormedical`): **INV-2026-0076, AED 24,085.00**, issued
16 Sep, due 16 Oct 2026 (47 days overdue on 2 Dec), status open (the running example). Its 8
invoices total AED 328,970.00, all past due on 2 Dec; the corpus bank files pay 0077 (41,685.00)
and 0081 + 0082 (36,680.00 + 53,270.00), so after `make demo` Al Noor owes between AED
**197,335.00** and 328,970.00: check **Invoices**.

## Before
1. `make up-lite` → `make demo p=Demo-Rimalcrest-2026` (fresh data) → **`make mcp-demo
   p=Demo-Rimalcrest-2026`** (adds the viewer `vera@…` and the second tenant `othertrading`
   with **Desert Pearl Trading LLC**, OT-2026-0001, AED 12,500.00).
2. `.env` has `SSO_FLOW_KEY` (from `make env`) and the MCP defaults (`.env.example`).
3. The user opens three PowerShell windows: `make api`, `make web`, `make mcp`.
   - Check: http://localhost:8001/.well-known/oauth-protected-resource/mcp shows
     `"authorization_servers": ["http://localhost:8000"]`;
     http://localhost:8000/.well-known/oauth-authorization-server shows
     `"code_challenge_methods_supported": ["S256"]`.

## Steps (one per reply in the live walkthrough)
1. In a fourth window:
   `claude mcp add --transport http --client-id cashflow-claude-code --callback-port 8721 cashflow http://localhost:8001/mcp`
   - Expect: "Added HTTP MCP server cashflow …".
2. Start `claude`, type `/mcp` → `cashflow` → **Authenticate**.
   - Expect: the browser opens `http://localhost:5173/oauth/consent?request=…`; not signed
     in → the sign-in form **on the consent page itself** → `omar@…` / the demo password →
     straight on to the consent screen (fixed 2 Dec: it used to land on the Dashboard).
3. The consent screen: "**Claude Code wants to access your receivables** — As **Omar Haddad**
   (controller) at **Rimalcrest Distribution LLC**", two scopes (`mcp:read`, `mcp:propose`),
   "The answer goes to **localhost:8721**", the amber localhost warning. **Allow**.
   - Expect: the browser goes to `localhost:8721/callback…` (Claude Code's page: signed in);
     `/mcp` shows `cashflow` connected with 6 tools.
   - **Audit** (as omar): `mcp.consent_granted`, `mcp.authorized`.
4. Ask: **"What's overdue for TechMart?"**
   - Expect: Claude calls `customer_overview` ("TechMart") (or `aging_summary`), answers with
     the overdue invoices, the total (between AED 848,811.00 and 1,339,118.00, see above), most
     overdue first, e-invoice and collection-case status per invoice. Compare with **Invoices**.
5. Ask: **"What does Al Noor owe us?"**
   - Expect: Al Noor Medical Supplies, INV-2026-0076 **AED 24,085.00** among the open invoices,
     the open total as on **Invoices**.
6. Ask: **"Show me the aging by customer"** → `aging_summary` group_by customer, most overdue
   first; the totals per bucket add up to the open total.
7. **Audit**: one `mcp.tool_called` per call (tool, `ok`, client `cashflow-claude-code`,
   argument sizes only: no customer name typed by Claude appears).

### The negatives
8. **Another tenant is invisible:** ask **"What does Desert Pearl Trading owe us?"**
   - Expect: "No customer matches" (Desert Pearl is in `othertrading`; Omar's token says
     Rimalcrest, and no tool takes a tenant).
9. **A viewer can't propose:** `/mcp` → `cashflow` → **Clear authentication**, then
   Authenticate again; in the browser **sign out** first (top right), sign in as
   `vera@…` (viewer). The consent screen marks `mcp:propose`: "Your role (viewer) can't do
   this". Allow.
   - Ask: "What's overdue for TechMart?" → it works (a viewer reads).
   - Ask: **"Propose a reminder for INV-2026-0076"** → the tool answers "Not allowed: your role
     (viewer) can't use mcp:propose"; **Audit** (as a controller): `mcp.tool_called`
     `propose_reminder`, outcome `refused`.
10. (Optional) As omar again, "Propose a reminder for INV-2026-0076" → an honest answer from
    the case's rules: without a collection case yet, `not_possible: no_case`; after
    `make collections-scan TENANT=rimalcrest NO_MODEL=1`, `not_possible: paused:no_allowlisted_contact`
    (the 4.1 start). Nothing is ever sent from Claude.
11. **Sign out** of the web app as omar → Claude Code's next question fails with "needs
    authentication" (logout revokes the grant at once; Audit `mcp.grant_revoked {logout}`).

## What to say (interview / demo)
- "Claude never gets our API's token. Our API is the OAuth server; it issues a 15-minute token
  whose audience is the MCP server only, after PKCE and a consent screen. Our API refuses that
  token, and the MCP server refuses ours."
- "Rights are the scope the person allowed, intersected with their role, inside their tenant.
  The tenant comes from the token; no tool even has a tenant argument."
- "Revocation is immediate: the MCP server checks the grant on every request, and signing out
  of the web app revokes it."
- "The assistant can ask for a reminder but never send one: the case drafts it and a person
  approves it in the app. Every call is audited with sizes only."
