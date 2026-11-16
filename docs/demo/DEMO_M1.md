# Demo 1 (M1): bank file → matched → approved → audited, in 2 minutes

**What it shows:** a UAE company's bank file is read, each payment is matched to its invoices by rules, the safe ones are applied at once, the rest wait for the right person (amount limits, two people above AED 25,000, nobody approves their own work), and every step is in a tamper-evident audit log.

**Before recording (5 minutes, once):**
1. `make up-lite` (Postgres, Redis, RustFS only). On the 8 GB laptop, close other apps.
2. `make demo p=Demo-Rimalcrest-2026` → resets the dev database and loads Rimalcrest: 10 customers, 100 invoices, 13 bank files, already matched (12 applied, 17 for review, 10 unmatched).
3. Terminal 2: `make api`. Terminal 3: `make web`.
4. Chrome → http://localhost:5173, zoom 110 %, one tab only. Keep `docs\demo\statement_2026-11-11.mt940` ready to pick.
5. Record with **Win + Alt + R** (Xbox Game Bar) or OBS. Speak slowly; the numbers matter more than the words.

| Who | Email | Password | Limit (payments) |
|---|---|---|---|
| Priya Nair, analyst | priya@rimalcrest-distribution.example.com | the one you gave `make demo` | AED 25,000 |
| Omar Haddad, controller | omar@rimalcrest-distribution.example.com | same | AED 250,000 |

---

## The script (about 2 minutes)

| # | Time | Click | Say |
|---|---|---|---|
| 1 | 0:00 | Sign in as **Priya**. The queue opens on **Waiting for review (17)**. | "This is Rimalcrest's AR analyst. Overnight, 13 bank files from their UAE banks were read: MT940, camt.053 and CSV. 39 payments. 12 were matched so safely they were applied automatically; 17 wait for a person; 10 had nothing to go on." |
| 2 | 0:15 | **Upload bank file** → pick `statement_2026-11-11.mt940`. | "Today's file arrives. It's checked to balance, stored once even if uploaded twice, and matched at once." Read the message: **4 payments → 1 applied automatically, 2 for review, 1 unmatched.** |
| 3 | 0:30 | Badges: **Waiting for review (19)**. Click **AED 22,485.00 · PAYMENT INV-2026-0019**. | "The reference names the invoice and the amount is exact, but the payer isn't named, so the rule is only 95 % sure: below our 98 % auto-apply line, a person decides." |
| 4 | 0:45 | **Approve AED 22,485.00** → "Approved and applied". | "22,485 is within Priya's limit, so her approval is final, and the money is applied to the invoice in the same transaction." |
| 5 | 0:55 | Click **AED 117,860.00 · BULK PYMT Nova Logistics**. Point at the 2 invoices. **Approve** → "Step 1 recorded. A controller must give the final approval." | "Two invoices, their open amounts add up exactly. But it's above Priya's 25,000: her approval is only step 1. Nothing has moved yet." |
| 6 | 1:10 | **Sign out** → sign in as **Omar**. The first tab is **Waiting for my approval (1)**, with a red badge. | "The controller doesn't scroll through everything: his first tab holds only what waits for him, within his limit, and never his own work." |
| 7 | 1:20 | Open it → **Approve AED 117,860.00** → "Approved and applied". | "Second person, higher limit: now the money moves, both invoices are paid." |
| 8 | 1:35 | Top menu **Audit log**. Point at the green **Chain intact** and the top rows. | "Every decision is in an append-only, hash-chained audit log: who, what, when. Change one old row and the chain check names the exact row." |
| 9 | 1:50 | (End on the audit log.) | "Rules first, people for the money, proof for the auditor. Next milestone: an AI step for the ambiguous payments, behind the same approvals." |

**If something goes wrong while recording:** Ctrl+C both terminals, run `make demo p=Demo-Rimalcrest-2026` again, start `make api` and `make web`, record again. Uploading the same file twice is safe ("already loaded").

## What each claim rests on (for questions)

| Claim in the video | Proof |
|---|---|
| 13 files, 39 payments, 12 / 17 / 10 | `make seed-demo` output; `tests/integration/test_cash_matching.py` |
| Balanced and stored once | BUILD_LOG #016; `test_bank_ingest.py` |
| 95 % / 98 % | BLUEPRINT §8.2 (R2 = 0.95), §8.4 (threshold 0.98); `evals/cash` (29 suggestions, 0 wrong) |
| Limits, two people, not your own | BUILD_LOG #012, #018; `test_approvals.py`, `test_cash_api.py` |
| Money moves with the final approval | `apply_proposal()` in the approval's transaction (BLUEPRINT "As built in 1.9") |
| Tamper-evident audit | BUILD_LOG #013; `test_audit_log.py` |
