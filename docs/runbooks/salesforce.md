# Runbook: connect a Salesforce org (phase 4.0)

The CRM connector reads accounts, their contacts and open deals from Salesforce, **read only**,
as a dedicated integration user (ADR-021 + its 4.0 amendment). This runbook sets up the free
**Developer Edition** org used for the demo, loads the demo data into it, and connects it.

**Checked live on 29–30 Nov 2026** against a real Developer Edition org (BUILD_LOG #048): every
step below is what the real screens showed, not what the docs said. Where the two differed, the
step says so.

Two apps, on purpose (least privilege):

| App (External Client App) | Flow | Who | Used by |
|---|---|---|---|
| **Cashflow Sync** | OAuth 2.0 **client credentials**, Run As = the integration user | nobody logs in | the worker (every 15 min), `make crm-connect`, `make crm-sync` |
| **Cashflow Seed** | OAuth 2.0 **authorization code + PKCE**, as the admin, no secret | you, in the browser, once | `make sf-seed` only (laptop) |

Nothing here costs money. Screen labels below are Salesforce's Lightning Setup as of Winter '27
(API v68.0); if a label moved, search for it in Setup's Quick Find box.

---

## 1. Sign up and set the basics (10 minutes)

1. Go to **developer.salesforce.com/signup** and fill the form with a **personal** e-mail address you
   own (never the employer's). **Company: `Rimalcrest Distribution LLC`** (never your employer's
   name: this is a personal project). Choose a username that looks like an e-mail but is unique
   worldwide (e.g. `you.cashflow@<something>.dev`; it doesn't need to receive mail). Confirm the
   e-mail you get, set the password.
2. **Write down the My Domain.** Setup (gear, top right) → Quick Find **My Domain**. It looks like
   `something-dev-ed.develop.my.salesforce.com`. This is `DOMAIN` for every command below.
3. **Company Information** (Setup → Quick Find **Company Information** → **Edit**):
   - Organization Name `Rimalcrest Distribution LLC`, Country **United Arab Emirates**;
   - Default Locale **English (United Arab Emirates)**, Default Language English, Default Time Zone
     **(GMT+04:00) Gulf Standard Time**;
   - **Currency Locale: English (United Arab Emirates) - AED** (the hold rule compares AED only).
   - Press **Save** and check the page afterwards: on the live run the first rename didn't stick
     because the edit wasn't saved. The page also shows **API Requests, Last 24 Hours: … (15,000
     max)**.
   - Leave **Activate Multiple Currencies** off (a single-currency org). Then the API has **no
     currency field**, so you state it at connect time (`CURRENCY=AED`, §6). To show the USD case
     live instead: Edit → tick **Activate Multiple Currencies** → Save → Setup → **Manage
     Currencies** → New → USD. Without it, `make sf-seed` writes the USD deal in AED and says so;
     the USD case is still proven by the tests and by `fake://corpus`.
4. **The 30-day rule.** A Developer Edition org that nobody logs into is flagged inactive and then
   **deleted** (Salesforce Help "Developer Org Expiration" and "Set Up Your Company": 45 days
   without a login; a login within 14 days of the warning e-mail reactivates it; after that it is
   gone for good). **Log in as the admin at least every 30 days** (calendar reminder). An API call
   by the integration user is **not** a login.

## 2. The integration user (read only) (15 minutes)

1. Setup → Quick Find **Users** → **New User**:
   - First Name empty, Last Name `Cashflow Integration`, Alias `cfint`, **Email = any address you
     own** (Salesforce sends the activation mail there; this user never logs in, and the address is
     never on our e-mail allowlist), Username e.g. `cashflow.integration@<yourname>-demo.dev`;
   - **User License: Salesforce Integration**, **Profile: Minimum Access - API Only Integrations**
     (this profile already grants API access). If your org shows no "Salesforce Integration"
     licence, use **User License: Salesforce**, **Profile: Read Only**.
   - Save. You never log in as this user.
2. Setup → Quick Find **Permission Sets** → **New**: Label `Cashflow CRM Read`, API Name
   **`Cashflow_CRM_Read`** (exactly: `make sf-seed` gives it access to our field by this name),
   License: **Salesforce API Integration** (or none, for the Read Only fallback) → Save.
3. In the permission set → **Object Settings**. **Save each object separately** and check it
   afterwards (live, one object wasn't saved and the first sync failed with `INVALID_TYPE`):
   - **Accounts** → Edit → **Read**, **View All Records**, **View All Fields** → Save;
   - **Contacts** → Edit → Read + View All Records + View All Fields → Save;
   - **Opportunities** → Edit → Read + View All Records + View All Fields → Save.
   - "View All" is now **two boxes** (records and fields). Tick both; **never Modify All** (or
     Create / Edit / Delete): the user stays read only.
4. **System Permissions** → Edit → tick **View Setup and Configuration** → Save. Needed to read
   the `Organization` object (the currency check at connect); without it the connect test answers
   `INVALID_TYPE` for Organization.
   - **"API Enabled" does not appear** in a permission set with the Salesforce API Integration
     licence: that's fine, the profile grants it.
5. Assign it. Either the permission set → **Manage Assignments** → **Add Assignment** → tick
   **Cashflow Integration** → Assign; or (simpler, it worked live) Setup → **Users** → Cashflow
   Integration → **Permission Set Assignments** → **Edit Assignments** → add `Cashflow CRM Read` →
   Save. The permission-set list is long: use the **letter filter** (C) at the top.

## 3. App 1: Cashflow Sync (client credentials) (10 minutes)

1. Setup → Quick Find **External Client App Manager** → **New External Client App**.
   - Name `Cashflow Sync`, Contact Email yours, **Distribution State: Local**.
   - **API (Enable OAuth Settings)**: tick **Enable OAuth**; Callback URL
     `https://localhost/unused` (not used by this flow, but required); OAuth Scopes: **Manage user
     data via APIs (api)** only.
   - **No space before or after the Callback URL.** Live, a trailing space made the form fail with
     a misleading error about the **API Name**.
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
2. Enable OAuth; **Callback URL `http://localhost:8719/callback`** (exactly, no trailing space);
   scope **api**.
3. Flow Enablement: **Enable Authorization Code and Credentials Flow**; Security: tick **Require
   Proof Key for Code Exchange (PKCE)** and untick **Require secret for Web Server Flow** (the live
   setup: no secret). Create.
4. Policies → Permitted Users: **All users may self-authorize** (only you log in to it).
5. Copy its Consumer Key into `.env`:
   ```
   SF_SEED_CLIENT_ID=<consumer key>
   SF_SEED_CLIENT_SECRET=          # empty: the app doesn't require a secret
   ```

## 5. Load the demo data: `make sf-seed`

```
make sf-seed DOMAIN=<my-domain>.develop.my.salesforce.com          # prints the plan, writes nothing
make sf-seed DOMAIN=<my-domain>.develop.my.salesforce.com YES=1    # opens the browser
```

- The plan lists the field, 11 accounts, 36 contacts and 15 deals, with the five demo cases and
  their close dates **moved to today** (whole weeks from the corpus date 2026-11-10; live on 30 Nov:
  21 days, 3 weeks).
- With `YES=1` the browser opens Salesforce's login: log in **as the admin**, Allow. The tab says
  "Cashflow Copilot received the answer". The token is used for this run only (never stored).
- It creates the External ID field `Account.Cashflow_Customer_Code__c` if missing (Tooling API)
  and gives the System Administrator profile and `Cashflow_CRM_Read` access to it; if the org
  refuses, it prints the clicks to make the field by hand and stops. Live result: field created +
  access granted; Account created 11, Contact 36, Opportunity 15.
- In a single-currency org whose currency the API can't report it says so: "this org has one
  currency and the API can't report it: connect with CURRENCY=AED …". When Company Information
  shows AED, declare it at connect (§6). (Fixed 2 Dec 2026; it used to say "unknown, not AED".)
- Every account is owned by you (the admin): a DE org has no licences for the seed's three
  salespeople. The task will say "confirm with <your name>".
- **The dates drift.** After a seed the cases stay right for 63 days (the "far" deal enters the
  90-day window on day 64; the hold deal closes on day 77). Run `make sf-seed … YES=1` again
  before each demo: it is idempotent and moves the dates back.

## 6. Connect and sync

```
make up-lite                                                    # Postgres + Redis + RustFS
make crm-connect TENANT=rimalcrest DOMAIN=<my-domain>.develop.my.salesforce.com CURRENCY=AED
make crm-sync TENANT=rimalcrest
```

- `crm-connect` does one test call (a token as the integration user + `SELECT COUNT() FROM
  Account WHERE Cashflow_Customer_Code__c != null`) and the currency check, then stores the
  connection with the secret envelope-encrypted. Expected: `connected …: Salesforce v68.0, 10
  linked accounts, API usage N/15000; one currency (AED, declared)`.
- **`CURRENCY=AED`** is for a single-currency org (the API can't tell its currency): it is stored as
  `currency_source=declared`. It is ignored for a multi-currency org (every deal carries its own
  code) and refused if the org reports another currency or the code isn't 3 letters. Without it a
  single-currency org shows `one currency (unknown)` and every deal would become a "check the deal
  currency" task.
- `crm-sync` expected: `accounts linked 10, unlinked (ignored) 1, contacts 35, opportunities 11`,
  then `sales holds (today …): opened 1 …, currency tasks +0` (+1 in a multi-currency org).
  A second run: all zeros, the hold kept.
- **A first sync that failed halfway** (e.g. a missing object permission) keeps what it already
  committed: each batch is stored with its cursor. The next good run then reports only the rest
  (live: accounts were stored by the failed run, so the good run showed contacts 35 and
  opportunities 11). That is correct, not data loss.
- The browser: **Needs a person** shows the task tagged **Sales hold** ("confirm with …") for
  controllers and admins, with **Release the hold** (disabled until a reason is typed);
  **Invoices** shows a "Sales hold" badge on Abu Dhabi Hospitality Group's invoices only;
  **Settings → Sales hold** has the two values (AED 100,000.00, 90 days).
- A released hold isn't opened again by later syncs (unless the deal grows past what the person
  saw).
- Every 15 minutes instead: `make up`, `make worker`, `make schedules` (creates
  `{tenant}:sched:crm-sync:{connection}` and the daily `{tenant}:sched:crm-daily:{connection}`).

Without a real org: `make crm-connect TENANT=rimalcrest DOMAIN=fake://corpus` (dev only) uses
the corpus org in memory, dates moved to today, with the USD case.

## 7. Probe: which object can't the integration user see?

`INVALID_TYPE` means "this object doesn't exist **for this user**", usually a missing object
permission. Ask for each object as the integration user (read only, 4 API calls), from the
`backend` folder in PowerShell:

```powershell
@'
import asyncio
from cashflow.config import load_settings
from cashflow.connectors.salesforce.client import SalesforceApiError, SalesforceClient

async def main() -> None:
    s = load_settings()
    sf = SalesforceClient("<my-domain>.develop.my.salesforce.com", s.sf_client_id,
                          s.sf_client_secret.get_secret_value())
    try:
        for obj in ("Account", "Contact", "Opportunity", "Organization"):
            try:
                print(obj, "OK", await sf.count(f"SELECT COUNT() FROM {obj}"))
            except SalesforceApiError as exc:
                print(obj, exc.error_code)
    finally:
        await sf.aclose()

asyncio.run(main())
'@ | uv run python -
```

Every line should say `OK` and a number. `Contact INVALID_TYPE` = the Contacts object permission
wasn't saved (§2.3); `Organization INVALID_TYPE` = View Setup and Configuration is missing (§2.4).
No secret is printed.

## 8. Contract tests (optional)

Add the **sync** app's values as `SF_CONTRACT_DOMAIN`, `SF_CONTRACT_CLIENT_ID`,
`SF_CONTRACT_CLIENT_SECRET` to `.env`, then `make test-salesforce` (read only; skipped when unset).

## 9. Disconnect

`make crm-disconnect TENANT=rimalcrest` → the connection disabled, its sealed secret deleted,
every active sales hold released (`crm_disconnected`), then `make schedules` removes the CRM
schedules. The synced CRM copies (accounts, contacts, deals) stay in our database for now
(retention undecided: open item). To revoke at Salesforce too: the app → Settings → revoke /
regenerate the secret.

## Troubleshooting

| You see | Why | Fix |
|---|---|---|
| `salesforce token: HTTP 400 invalid_client` | wrong key or secret | copy them again (§3.3) |
| `salesforce token: HTTP 400 invalid_grant` | no Run As user, or the user is inactive | §3.2 |
| `INVALID_TYPE` on the first sync | the integration user can't see an object (live: Contact not saved) | §7 probe, then §2.3 (save each object) |
| `INVALID_TYPE` for Organization at connect | View Setup and Configuration missing | §2.4 |
| `one currency (unknown)` at connect | a single-currency org has no currency field in the API | connect again with `CURRENCY=AED` (§6) |
| `the org says its currency is X, not AED` | the declared code doesn't match the org | Company Information → Currency Locale (§1.3) |
| `salesforce query: HTTP 400 INVALID_FIELD` on our field | the field is missing, or the integration user can't see it | run `make sf-seed`, or §5's hand clicks (Read access in `Cashflow_CRM_Read`) |
| External Client App form: error about "API Name" | a space before/after the Callback URL | remove it (§3.1) |
| no "API Enabled" box in the permission set | normal for the Salesforce API Integration licence | nothing: the profile grants API |
| Company name or locale back to the old value | the edit wasn't saved | Edit → change → **Save**, check the page |
| `[stopped early: API budget]` | the org used 80 % of its 15,000 calls in 24 h | wait; our sync uses about 4-6 calls a run (~500 a day) |
| `accounts linked 0, unlinked 11` | our customers have no `code` yet (a database migrated to 0021 but not synced from the ERP since) | `make demo` (re-seed) or one ERP sync, then `make crm-sync` again |
| every deal is a "check the deal currency" task | the stored currency isn't AED (or unknown) | §1.3, then `make crm-connect … CURRENCY=AED` again |
| login page says the org is inactive | the 45-day rule | log in from the e-mail link within 14 days |
