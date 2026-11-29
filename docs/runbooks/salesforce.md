# Runbook: connect a Salesforce org (phase 4.0)

The CRM connector reads accounts, their contacts and open deals from Salesforce, **read only**,
as a dedicated integration user (ADR-021 + its 4.0 amendment). This runbook sets up the free
**Developer Edition** org used for the demo, loads the demo data into it, and connects it.

Two apps, on purpose (least privilege):

| App (External Client App) | Flow | Who | Used by |
|---|---|---|---|
| **Cashflow Sync** | OAuth 2.0 **client credentials**, Run As = the integration user | nobody logs in | the worker (every 15 min), `make crm-connect`, `make crm-sync` |
| **Cashflow Seed** | OAuth 2.0 **web server flow + PKCE**, as the admin | you, in the browser, once | `make sf-seed` only (laptop) |

Nothing here costs money. Screen labels below are Salesforce's Lightning Setup as of Winter '27
(API v68.0); if a label moved, search for it in Setup's Quick Find box.

---

## 1. Sign up and set the basics (10 minutes)

1. Go to **developer.salesforce.com/signup**, fill the form with a **personal** e-mail (never the
   employer's), choose a username that looks like an e-mail but is unique worldwide (e.g.
   `you.cashflow@dev.example` — it doesn't need to receive mail). Confirm the e-mail you get, set
   the password.
2. **Write down the My Domain.** Setup (gear, top right) → Quick Find **My Domain**. It looks like
   `something-dev-ed.develop.my.salesforce.com`. This is `DOMAIN` for every command below.
3. **Currency = AED** (the hold rule compares AED only): Setup → **Company Information** → **Edit**
   → **Currency Locale: English (United Arab Emirates)**, **Default Locale** the same → Save. If the
   org already shows "Activate Multiple Currencies", leave it **off** unless you want to show the
   USD case live (then: Edit → tick **Activate Multiple Currencies** → Save → Setup → **Manage
   Currencies** → New → USD). Without it, `make sf-seed` writes the USD deal in AED and says so;
   the USD case is still proven by the tests and by `fake://corpus`.
4. **The 45-day rule.** A Developer Edition org that nobody logs into is flagged inactive and then
   **deleted** (Salesforce Help "Developer Org Expiration" and "Set Up Your Company": logins
   within 14 days of the warning e-mail reactivate it; after that it is gone for good). **Log in at
   least every 30 days** (calendar reminder). An API call by the integration user is not a login.

## 2. The integration user (read only) (10 minutes)

1. Setup → Quick Find **Users** → **New User**:
   - Last Name `Cashflow Integration`, Alias `cfint`, Email = your own address, Username e.g.
     `cashflow.integration@<yourname>.dev.example`;
   - **User License: Salesforce Integration**, **Profile: Minimum Access - API Only Integrations**.
     (If your org shows no "Salesforce Integration" licence, use **User License: Salesforce**,
     **Profile: Read Only**; Developer Edition has two of those.)
   - Save. You never log in as this user.
2. Setup → **Permission Sets** → **New**: Label `Cashflow CRM Read`, API Name **`Cashflow_CRM_Read`**
   (exactly: `make sf-seed` gives it access to our field by this name), License: **Salesforce API
   Integration** (or none, for the Read Only fallback) → Save.
3. In the permission set → **Object Settings**:
   - **Accounts** → Edit → **Read** and **View All** (nothing else) → Save;
   - **Contacts** → Read + View All → Save;
   - **Opportunities** → Read + View All → Save.
   ("View All" = it sees every record regardless of sharing; still read only.)
4. **System Permissions** → Edit → **API Enabled** (if not already) → Save.
5. **Manage Assignments** → Add Assignment → tick **Cashflow Integration** → Assign.

## 3. App 1: Cashflow Sync (client credentials) (10 minutes)

1. Setup → Quick Find **External Client App Manager** → **New External Client App**.
   - Name `Cashflow Sync`, Contact Email yours, **Distribution State: Local**.
   - **API (Enable OAuth Settings)**: tick **Enable OAuth**; Callback URL
     `https://localhost/unused` (not used by this flow, but required); OAuth Scopes: **Manage user
     data via APIs (api)** only.
   - **Flow Enablement**: tick **Enable Client Credentials Flow** (confirm the warning). Leave the
     others off.
   - Security: leave **Require secret for Web Server Flow** on; untick the refresh-token options.
   - Create.
2. In the app → **Policies** tab → **Edit** → **OAuth Policies** → **Client Credentials Flow** (or
   "Enable Client Credentials Flow" under OAuth Flows and External Client App Enhancements) →
   **Run As (Username)** = the integration user's username → Save. Without it the token call
   fails with `invalid_grant` ("no client credentials user enabled").
3. **Settings** tab → **OAuth Settings** → **Consumer Key and Secret** (Salesforce sends you a
   verification code) → copy both.
4. Put them in **`.env`** (never in a committed file, a chat or a screenshot):
   ```
   SF_CLIENT_ID=<consumer key>
   SF_CLIENT_SECRET=<consumer secret>
   ```
   Rotate the secret if it is ever seen anywhere else (Settings → Consumer Key and Secret →
   generate a new secret, then `make crm-connect` again).

## 4. App 2: Cashflow Seed (admin, PKCE) (5 minutes)

1. External Client App Manager → **New External Client App**: Name `Cashflow Seed`, Local.
2. Enable OAuth; **Callback URL `http://localhost:8719/callback`** (exactly); scope **api**.
3. Flow Enablement: **Enable Authorization Code and Credentials Flow**; Security: tick **Require
   Proof Key for Code Exchange (PKCE)**; you may untick **Require secret for Web Server Flow**
   (then leave `SF_SEED_CLIENT_SECRET` empty). Create.
4. Policies → Permitted Users: **All users may self-authorize** (only you log in to it).
5. Copy its Consumer Key (and secret, if required) into `.env`:
   ```
   SF_SEED_CLIENT_ID=<consumer key>
   SF_SEED_CLIENT_SECRET=          # empty if the app doesn't require it
   ```

## 5. Load the demo data: `make sf-seed`

```
make sf-seed DOMAIN=<my-domain>.develop.my.salesforce.com          # prints the plan, writes nothing
make sf-seed DOMAIN=<my-domain>.develop.my.salesforce.com YES=1    # opens the browser
```

- The plan lists the field, 11 accounts, 36 contacts and 15 deals, with the five demo cases and
  their close dates **moved to today** (whole weeks from the corpus date 2026-11-10).
- With `YES=1` the browser opens Salesforce's login: log in **as the admin**, Allow. The tab says
  "Cashflow Copilot received the answer". The token is used for this run only (never stored).
- It creates the External ID field `Account.Cashflow_Customer_Code__c` if missing (Tooling API)
  and gives the System Administrator profile and `Cashflow_CRM_Read` access to it; if the org
  refuses, it prints the clicks to make the field by hand and stops.
- Every account is owned by you (the admin): a DE org has no licences for the seed's three
  salespeople. The task will say "confirm with <your name>".
- **The dates drift.** After a seed the cases stay right for 63 days (the "far" deal enters the
  90-day window on day 64; the hold deal closes on day 77). Run `make sf-seed … YES=1` again
  before each demo: it is idempotent and moves the dates back.

## 6. Connect and sync

```
make up-lite                                                    # Postgres + Redis + RustFS
make crm-connect TENANT=rimalcrest DOMAIN=<my-domain>.develop.my.salesforce.com
make crm-sync TENANT=rimalcrest
```

- `crm-connect` does one test call (a token as the integration user + `SELECT COUNT() FROM
  Account WHERE Cashflow_Customer_Code__c != null`) and the currency check, then stores the
  connection with the secret envelope-encrypted. Expected: `connected …: Salesforce v68.0, 10
  linked accounts, API usage N/15000; one currency (AED)`.
- `crm-sync` expected: `accounts linked 10, unlinked (ignored) 1, contacts 35, opportunities 11`,
  then `sales holds (today …): opened 1 …, currency tasks +0` (+1 in a multi-currency org).
  A second run: all zeros.
- The browser: **Needs a person** shows the task tagged **Sales hold** ("confirm with …") with
  **Release the hold** (controllers and admins); **Invoices** marks Abu Dhabi Hospitality Group;
  **Settings → Sales hold** has the two values.
- Every 15 minutes instead: `make up`, `make worker`, `make schedules` (creates
  `{tenant}:sched:crm-sync:{connection}` and the daily `{tenant}:sched:crm-daily:{connection}`).

Without a real org: `make crm-connect TENANT=rimalcrest DOMAIN=fake://corpus` (dev only) uses
the corpus org in memory, dates moved to today, with the USD case.

## 7. Contract tests (optional)

Add the **sync** app's values as `SF_CONTRACT_DOMAIN`, `SF_CONTRACT_CLIENT_ID`,
`SF_CONTRACT_CLIENT_SECRET` to `.env`, then `make test-salesforce` (read only; skipped when unset).

## 8. Disconnect

`make crm-disconnect TENANT=rimalcrest` → the connection disabled, its sealed secret deleted,
every active sales hold released (`crm_disconnected`), then `make schedules` removes the CRM
schedules. To revoke at Salesforce too: the app → Settings → revoke / regenerate the secret.

## Troubleshooting

| You see | Why | Fix |
|---|---|---|
| `salesforce token: HTTP 400 invalid_client` | wrong key or secret | copy them again (§3.3) |
| `salesforce token: HTTP 400 invalid_grant` | no Run As user, or the user is inactive | §3.2 |
| `salesforce query: HTTP 400 INVALID_FIELD` | the field is missing, or the integration user can't see it | run `make sf-seed`, or §5's hand clicks (Read access in `Cashflow_CRM_Read`) |
| `[stopped early: API budget]` | the org used 80 % of its 15,000 calls in 24 h | wait; our sync uses about 4-6 calls a run (~500 a day) |
| `accounts linked 0, unlinked 11` | our customers have no `code` yet (a database migrated to 0021 but not synced from the ERP since) | `make demo` (re-seed) or one ERP sync, then `make crm-sync` again |
| every deal is a "check the deal currency" task | the org's currency isn't AED | §1.3, then `make crm-connect` again |
| login page says the org is inactive | the 45-day rule | log in from the e-mail link within 14 days |
