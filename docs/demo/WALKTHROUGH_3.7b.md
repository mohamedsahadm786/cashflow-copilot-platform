# Walkthrough 3.7b: the tenant settings tab and dual approval (about 8 minutes)

**What it shows:** the company's admin sets its own approval policy on a screen: who may approve how much, and an optional **dual approval** amount above which two different people must approve, whatever the first one's limit ("four eyes"). A controller whose limit covers a payment gets only step 1; a second controller finishes it; nobody approves twice. The admin is warned when giving their own role a limit. **Strict mode** (the 3.7b follow-up, on by default): above the amount, *both* people must be within their own limit, so someone with a small limit can't even give the first approval; the screen shows the Approve button greyed out with the reason. The button also knows the limits: greyed out with the reason when my final approval is over my limit, and **Hand over to the ERP** instead of Approve when an amount is above every limit. An analyst can't change any of it: the API refuses, not just the screen.

**Before (5 minutes, once):**
1. `make up-lite` (Postgres, Redis, RustFS only). On the 8 GB laptop, close other apps.
2. `make demo p=Demo-Rimalcrest-2026` → Rimalcrest: 12 applied automatically, **17 for review**, 10 unmatched. Dual approval is **off** after `make demo` (no rule is seeded), so the earlier demos work as before. (`make demo` also migrates to head, which adds migration 0019's `strict` flag, on by default. With an existing dev database instead: `make db-upgrade` first.)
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
| 3 | Tab **Dual approval**. | "Payments above (AED)" and "Credit notes above (AED)" are empty, each says **Off**. The checkbox **"Both approvers must be within their own limit (strict)"** is ticked, with "On: above the amount, someone whose limit doesn't cover it can't give the first approval either." Leave it ticked. |
| 4 | Type `0` in **Payments above (AED)**. | Red **"Must be more than 0"**; **Save dual approval** is greyed out. |
| 5 | Clear it, type `20000`. | The hint reads **"Two people above AED 20,000.00"**. |
| 6 | **Save dual approval**. | Green **"Saved. It applies to the next decision, also on items already waiting."** |
| 7 | Top menu **Audit log**. | The newest row is **dual_approval.replaced** by Rimalcrest Admin; its details (JSON) hold `"before":{"rules":[],"strict":true}` and an `"after"` with `"action_type":"payment_allocation"`, `"above_amount":"20000.00"` and `"strict":true`. |
| 8 | **Sign out**. | |

## Part 2: two different controllers

| # | Click | Expected |
|---|---|---|
| 9 | Sign in as **omar@…**. Tab **Waiting for review**. | The list includes **AED 89,950.00 · BULK PYMT Al Noor Medical INV-2026-0081 INV-2026-0082**. |
| 10 | Open it → **Approve AED 89,950.00**. | **"Step 1 recorded. Above its dual-approval amount this company needs two people: a different controller must give the final approval."** Nothing is applied yet, although 89,950 is well within Omar's AED 250,000. |
| 11 | Look at the line again (it reloads by itself). | No **Approve** or **Reject** button any more, only the grey note **"You gave the first approval. Waiting for a different person."** The API still refuses a second approval from Omar (403 `maker-checker`, tested in `test_above_the_dual_amount_two_different_people_must_approve`); the screen just doesn't offer the click. (While a click is being sent, the button reads **"Approving…"** and both buttons are greyed out: no double submit.) |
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

## Part 3b: strict mode (both approvers within their own limit)

The admin now has an AED 10,000 payment limit (step 17), and dual approval is at AED 20,000 with strict on. The payment used: the spare **AED 89,525.00 · BULK PYMT Gulf Stars INV-2026-0020 INV-2026-0021**.

| # | Click | Expected |
|---|---|---|
| 19 | Still as **admin@…**: the review queue → tab **Waiting for review** → open **AED 89,525.00 · BULK PYMT Gulf Stars**. | **Approve AED 89,525.00** is greyed out; hovering it (and the grey note under it) says **"Above 20,000.00 AED this company needs two people who can each approve this amount. 89,525.00 AED > 10,000.00 AED for tenant_admin. Someone whose own limit covers it must give the first approval."** **Reject** stays active (rejecting moves no money). The API refuses the same click with 403 `not-authorised-for-dual-approval` and records nothing (`test_strict_refuses_a_first_approval_over_the_approvers_limit`). |
| 20 | **Settings → Dual approval**: untick **"Both approvers must be within their own limit (strict)"**. The hint reads "Off: above the amount, someone over their limit may give the first approval; a higher limit finishes it." → **Save dual approval**. | "Saved." **Audit log**: a new **dual_approval.replaced** with `"strict":true` before and `"strict":false` after. |
| 21 | Back to the AED 89,525.00 line → **Approve AED 89,525.00** (now active). | **"Step 1 recorded. A controller must give the final approval."** (the 3.7b behaviour: over the admin's own limit, so a plain step 1). Omar or Sara can finish it from **Waiting for my approval**. |
| 22 | **Settings → Dual approval**: tick **strict** again → **Save dual approval**. Then **Approval limits**: clear **Tenant admin Payments** → **Save limits**. | "Saved." (no warning). The admin can't approve again; the demo is back to the defaults (plus dual approval at 20,000, strict). The step 1 given while strict was off (step 21) **stays**: strict only judges new first approvals, and the finisher still needs a limit that covers the amount. |

## Part 3c: the button knows the limits (final approval over my limit, above every limit)

Two more states of the Approve button (fix after the live walkthrough, 29 Nov 2026). Both come from the server (`GET /bank-lines/{id}`: `approve_blocked_reason`, `above_every_limit`, `highest_approval_limit`), computed by the engine's own limit lookups; the approve endpoint stays the real guard.

| # | Click | Expected |
|---|---|---|
| 22a | Sign out; sign in as **priya@…** (analyst, AED 25,000) → **Waiting for review** → open **AED 89,525.00 · BULK PYMT Gulf Stars** (it has the admin's step 1 from step 21, status "Waiting for a controller"). | **Approve AED 89,525.00** is greyed out; the tooltip and the grey note under it say **"This needs a final approval from someone whose limit covers AED 89,525.00; your limit is AED 25,000.00 (analyst)."** **Reject** stays active. Before this fix the button was clickable and answered 403 "Amount above your approval limit" (the API still does: `test_the_screen_knows_a_final_approval_is_over_my_limit`). |
| 22b | Sign out; sign in as **omar@…** → open the same line. | **Approve AED 89,525.00** is active (within his AED 250,000). Don't click it yet if you want to keep it for later; otherwise it is approved and applied. |
| 22c | Still as Omar: **Waiting for review** → open **AED 746,640.00 · BULK PYMT Dubai Fashion INV-2026-0042 INV-2026-0043** (statement 09/11/2026), above the controllers' AED 250,000. | No **Approve** button. An amber note: **"Above every approval limit in this company (highest: AED 250,000.00). It has to be handled in the ERP under your delegation of authority."** and a button **Hand over to the ERP** (plus **Reject**). |
| 22d | **Hand over to the ERP**. | (While sending: "Handing over…".) Green **"Above every approval limit: a task was created to handle it in the ERP."** The suggestion's status now reads **Handle in the ERP** (`needs_manual_action`) and the task "Handle in the ERP: 746,640.00 AED is above every approval limit" is open for a controller. It is the same approve call as before (`POST /proposals/{id}/approve`), so the server rule is unchanged (1.4b). |
| 22e | Open the line again. | No hand-over button and no notice any more (nothing is waiting for a decision), only its existing state. |

## Part 4: an analyst can't change settings (screen and API)

| # | Click / command | Expected |
|---|---|---|
| 23 | Sign out; sign in as **priya@…**. | No **Settings** in the top menu. |
| 24 | Type http://localhost:5173/settings in the address bar. | **"Settings are for tenant admins. Ask your admin to change limits, dual approval, email caps or bank accounts."** Nothing is loaded. |
| 25 | The API itself, in PowerShell (replace the password): see the block below. | **`403`** and the problem `forbidden`: "Your role (analyst) can't do this (manage_tenant)." |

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
| 26 | As admin: **Settings → Email caps**. | "Emails to one contact per day (1–10)" = **3**, "for the whole company per day (1–5,000)" = **500**. Type `11` → **"A whole number from 1 to 10"**, Save greyed out. `5` → **Save email caps** → "Saved. The next email is counted against them." Audit: **email_caps.changed** (before 3/500, after 5/500). |
| 27 | **Settings → Bank accounts**. | The 3 demo IBANs. **Remove** any of them → **"Bank statements were loaded for AE…; it can't be removed."** (409 `bank-account-in-use`: their statements are in the books). |

**To reset:** `make demo p=Demo-Rimalcrest-2026` (dual approval off again, strict on, limits back to the defaults).

## What each claim rests on

| Claim | Proof |
|---|---|
| Above the amount, a controller's approval is only step 1; a second person finishes; nobody approves twice | `test_settings.py::test_above_the_dual_amount_two_different_people_must_approve` |
| Exactly the amount = one approval | `test_exactly_the_dual_amount_is_one_approval` |
| Rules are read when someone decides (a change between step 1 and step 2 applies) | `test_limits_changed_between_step_1_and_step_2_apply_to_step_2`, `test_a_lowered_limit_turns_a_final_approval_into_step_1` |
| Credit notes too | `test_credit_note_saga.py::test_dual_approval_on_credit_notes_needs_two_analysts` |
| 403 on every write for non-admins; 422 on bad values; the database checks too | `test_every_settings_write_needs_a_tenant_admin`, `test_bad_*`, `test_the_database_holds_the_ranges_too` |
| Strict on: a first approval over the approver's own limit is refused (403 `not-authorised-for-dual-approval`, nothing recorded); two people within their limits finish it; strict off = the old step 1; below the amount nothing changes; the switch is audited; an earlier step 1 stays | `test_strict_refuses_a_first_approval_over_the_approvers_limit`, `test_strict_off_lets_a_low_limit_give_step_1`, `test_strict_changes_nothing_below_the_dual_amount`, `test_switching_strict_is_audited_and_omitting_it_keeps_it`, `test_a_step_1_given_before_strict_was_switched_on_stays`; credit notes: `test_credit_note_saga.py::test_strict_dual_approval_refuses_an_analyst_over_her_limit`; `backend/tests/unit/test_approvals_strict.py` |
| The Approve button: greyed out while sending, a note after my own step 1, greyed out with the reason when strict would refuse | `frontend/src/test/app.test.tsx` ("the Approve button (3.7b follow-up)") |
| The Approve button knows the limits: greyed out with the reason when my final approval is over my limit; "Hand over to the ERP" with the highest limit above every limit (same approve call, a manual task) | `test_settings.py::test_the_screen_knows_a_final_approval_is_over_my_limit`, `test_the_screen_knows_an_item_is_above_every_limit`, `test_a_normal_approval_has_nothing_to_say`; credit notes: `test_credit_note_saga.py::test_the_dispute_screen_knows_*`; `backend/tests/unit/test_approvals_strict.py` (`approve_view`); `frontend/src/test/app.test.tsx` |
| Self-promotion warning and audit mark | `test_an_admin_giving_their_own_role_a_limit_is_warned_and_marked`; `frontend/src/test/settings.test.tsx` |
| An account with statements can't be removed | `test_bank_accounts_api.py::test_an_account_with_statements_cannot_be_removed` |
