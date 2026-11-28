# Walkthrough 3.7b: the tenant settings tab and dual approval (about 6 minutes)

**What it shows:** the company's admin sets its own approval policy on a screen: who may approve how much, and an optional **dual approval** amount above which two different people must approve, whatever the first one's limit ("four eyes"). A controller whose limit covers a payment gets only step 1; a second controller finishes it; nobody approves twice. The admin is warned when giving their own role a limit, and an analyst can't change any of it: the API refuses, not just the screen.

**Before (5 minutes, once):**
1. `make up-lite` (Postgres, Redis, RustFS only). On the 8 GB laptop, close other apps.
2. `make demo p=Demo-Rimalcrest-2026` → Rimalcrest: 12 applied automatically, **17 for review**, 10 unmatched. Dual approval is **off** after `make demo` (no rule is seeded), so the earlier demos work as before.
3. Terminal 2: `make api`. Terminal 3: `make web`. Chrome → http://localhost:5173.

| Who | Email | Role | Payment limit (§5.1 defaults) |
|---|---|---|---|
| Rimalcrest Admin | admin@rimalcrest-distribution.example.com | tenant admin | none (can't approve) |
| Omar Haddad | omar@rimalcrest-distribution.example.com | controller | AED 250,000 |
| Sara Khan | sara@rimalcrest-distribution.example.com | controller | AED 250,000 |
| Priya Nair | priya@rimalcrest-distribution.example.com | analyst | AED 25,000 |

Company code: `rimalcrest` (pre-filled). Password: the one given to `make demo`.

**The payment used:** **AED 89,950.00 · BULK PYMT Al Noor Medical INV-2026-0081 INV-2026-0082** (statement 08/11/2026, rule `multi_reference`, two invoices). It is in the review queue after `make demo`, above AED 20,000 and within a controller's AED 250,000, so without the rule Omar alone would approve it. (Checked against the seed on 28 Nov 2026: the 17 review proposals run from AED 89,525.00 to AED 1,054,800.00; the ones within AED 250,000 are 89,525.00, 89,950.00, 108,000.00, 118,110.00, 118,980.00, 122,220.00, 140,300.00, 170,570.00, 177,612.00, 179,283.00 and 200,000.00. **Spare:** AED 89,525.00 · BULK PYMT Gulf Stars INV-2026-0020 INV-2026-0021.)

---

## Part 1: the admin sets dual approval

| # | Click | Expected |
|---|---|---|
| 1 | Sign in as **admin@…**. | The top menu has **Settings** (only tenant admins see it). |
| 2 | **Settings**. | Four tabs: **Approval limits**, Dual approval, Email caps, Bank accounts. The limits table shows Analyst: Payments 25000.00, Credit notes 5000.00, may approve emails ✔; Controller: 250000.00, 50000.00, ✔; Tenant admin: empty ("can't approve"). |
| 3 | Tab **Dual approval**. | "Payments above (AED)" and "Credit notes above (AED)" are empty, each says **Off**. |
| 4 | Type `0` in **Payments above (AED)**. | Red **"Must be more than 0"**; **Save dual approval** is greyed out. |
| 5 | Clear it, type `20000`. | The hint reads **"Two people above AED 20,000.00"**. |
| 6 | **Save dual approval**. | Green **"Saved. It applies to the next decision, also on items already waiting."** |
| 7 | Top menu **Audit log**. | The newest row is **dual_approval.replaced** by Rimalcrest Admin; its details (JSON) hold `"before":[]` and an `"after"` list with `"action_type":"payment_allocation"` and `"above_amount":"20000.00"`. |
| 8 | **Sign out**. | |

## Part 2: two different controllers

| # | Click | Expected |
|---|---|---|
| 9 | Sign in as **omar@…**. Tab **Waiting for review**. | The list includes **AED 89,950.00 · BULK PYMT Al Noor Medical INV-2026-0081 INV-2026-0082**. |
| 10 | Open it → **Approve AED 89,950.00**. | **"Step 1 recorded. Above its dual-approval amount this company needs two people: a different controller must give the final approval."** Nothing is applied yet, although 89,950 is well within Omar's AED 250,000. |
| 11 | Click **Approve AED 89,950.00** again (the line still waits, so the button is still there). | Refused in red: **"A second person must make the final decision. You gave the first approval for this item."** (403 `maker-checker`): the same person can't approve twice. |
| 12 | Tab **Waiting for my approval**. | It is **not** there for Omar (his own step 1). **Sign out.** |
| 13 | Sign in as **sara@…**. | The first tab, **Waiting for my approval (1)**, holds the AED 89,950.00 line. |
| 14 | Open it → **Approve AED 89,950.00**. | **"Approved and applied: AED 89,950.00"**: both invoices are paid. |
| 15 | **Sign out**, sign in as **omar@…** → **Audit log**. | Newest first: `payment_proposal.applied` (Sara), `payment_proposal.approved` (Sara), `payment_proposal.approved_step1` (Omar; its details include `"dual_approval":true`). |

## Part 3: the self-promotion warning

| # | Click | Expected |
|---|---|---|
| 16 | Sign out; sign in as **admin@…** → **Settings** → **Approval limits**. | No warning yet. |
| 17 | In **Tenant admin Payments**, type `10000` → **Save limits**. | Amber **"Warning: you gave your own role (tenant admin) an approval limit. The person who sets the limits can now also use them. This change is marked in the audit log."** |
| 18 | **Audit log**. | The newest row is **approval_limits.replaced**, details with the whole table `before` and `after`, and **`"self_promotion":true`**. |
| 19 | Back to **Settings → Approval limits**: clear **Tenant admin Payments** → **Save limits**. | "Saved." (no warning). The admin can't approve again; the demo is back to the defaults (plus dual approval at 20,000). |

## Part 4: an analyst can't change settings (screen and API)

| # | Click / command | Expected |
|---|---|---|
| 20 | Sign out; sign in as **priya@…**. | No **Settings** in the top menu. |
| 21 | Type http://localhost:5173/settings in the address bar. | **"Settings are for tenant admins. Ask your admin to change limits, dual approval, email caps or bank accounts."** Nothing is loaded. |
| 22 | The API itself, in PowerShell (replace the password): see the block below. | **`403`** and the problem `forbidden`: "Your role (analyst) can't do this (manage_tenant)." |

```powershell
$login = @{ tenant = "rimalcrest"; email = "priya@rimalcrest-distribution.example.com"; password = "Demo-Rimalcrest-2026" } | ConvertTo-Json
$token = (Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/auth/login -ContentType application/json -Body $login).access_token
$rules = '{"rules": []}'
try {
  Invoke-RestMethod -Method Put -Uri http://localhost:8000/api/v1/settings/dual-approval -ContentType application/json -Body $rules -Headers @{ Authorization = "Bearer $token" }
} catch { $_.Exception.Response.StatusCode.value__; $_.ErrorDetails.Message }
```

## Optional: the other two tabs

| # | Click | Expected |
|---|---|---|
| 23 | As admin: **Settings → Email caps**. | "Emails to one contact per day (1–10)" = **3**, "for the whole company per day (1–5,000)" = **500**. Type `11` → **"A whole number from 1 to 10"**, Save greyed out. `5` → **Save email caps** → "Saved. The next email is counted against them." Audit: **email_caps.changed** (before 3/500, after 5/500). |
| 24 | **Settings → Bank accounts**. | The 3 demo IBANs. **Remove** any of them → **"Bank statements were loaded for AE…; it can't be removed."** (409 `bank-account-in-use`: their statements are in the books). |

**To reset:** `make demo p=Demo-Rimalcrest-2026` (dual approval off again, limits back to the defaults).

## What each claim rests on

| Claim | Proof |
|---|---|
| Above the amount, a controller's approval is only step 1; a second person finishes; nobody approves twice | `test_settings.py::test_above_the_dual_amount_two_different_people_must_approve` |
| Exactly the amount = one approval | `test_exactly_the_dual_amount_is_one_approval` |
| Rules are read when someone decides (a change between step 1 and step 2 applies) | `test_limits_changed_between_step_1_and_step_2_apply_to_step_2`, `test_a_lowered_limit_turns_a_final_approval_into_step_1` |
| Credit notes too | `test_credit_note_saga.py::test_dual_approval_on_credit_notes_needs_two_analysts` |
| 403 on every write for non-admins; 422 on bad values; the database checks too | `test_every_settings_write_needs_a_tenant_admin`, `test_bad_*`, `test_the_database_holds_the_ranges_too` |
| Self-promotion warning and audit mark | `test_an_admin_giving_their_own_role_a_limit_is_warned_and_marked`; `frontend/src/test/settings.test.tsx` |
| An account with statements can't be removed | `test_bank_accounts_api.py::test_an_account_with_statements_cannot_be_removed` |
