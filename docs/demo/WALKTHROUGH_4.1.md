# Walkthrough 4.1: collections (dunning) — notes for the live run

> **As rehearsed (2 Dec 2026, Demo 4 walkthrough), fixed on `fix/demo4-findings`:**
> - An **analyst** on the final notice saw Approve greyed out but **Reject** enabled (the
>   API refused it, 403). Reject is now greyed out with the same sentence.
> - An accidental edit doubled a sentence ("…help resolve it. please contact us…") and the
>   second approver didn't notice. The approver now sees **what the editor changed** (a
>   word-level before/after diff, also in the 3.9 dispute reply panel), and the edited
>   text must pass the same code checks as a draft (here: `repeated_text`) before
>   Approve works (else 422 `edit-fails-checks`).
> - The timeline read "message approved (step: 1) · Sara Khan" next to "reminder approved
>   (step: 3)". Now: "message approved by Sara Khan (final approval)" and "reminder
>   approved (reminder step 3: final notice)".
> - Days overdue counted to the real today while `make collections-scan TODAY=2026-11-15`
>   ran as of 15 Nov. The page now shows the case's own as-of: **"30 (as of 15/11/2026)"**.

**Status:** written with the build (30 Nov 2026); **rehearsed live on 2 Dec 2026** (the
findings above are fixed; the steps below are as built).

**The story:** Al Noor Medical Supplies owes **AED 24,085.00** on **INV-2026-0076**, due
**16 Oct 2026**. On **15 Nov 2026** it is 30 days overdue: the **final notice** is due. The
system drafts it, a controller approves it, it is sent last through the guarded path. Abu
Dhabi Hospitality's cases stay **paused** while its CRM sales hold is active.

## Before
1. `make up-lite` → `make demo p=…` (fresh demo data).
2. The user runs `make api` and `make web` in two PowerShell windows.
3. AI: with no Anthropic credit, use `NO_MODEL=1` (the reviewed template, honest label in the
   draft: "the model's draft was not used: model_error:unavailable"). With credit and a
   recording of these exact facts, `LLM_MODE=replay`; otherwise `LLM_MODE=live` ($~0.02 a draft,
   Sonnet).

## Steps (one per reply in the live walkthrough)
1. `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1`
   - Expect: one case per overdue open invoice. **INV-2026-0076 → `wait no_allowlisted_contact`**:
     Al Noor's two ERP contacts are an Operations Manager and a Medical Director (role `other`),
     not AR / finance, so **no draft** and one task.
2. Browser → **Needs a person**: the task "No allowlisted AR contact for invoice
   INV-2026-0076…" (`collection_no_contact`). → **Collections**: the case `Paused: no
   allowlisted AR contact`.
3. Add Al Noor's AR contact the legitimate way (as the AR team would):
   `make demo-contact TENANT=rimalcrest CUSTOMER=alnoormedical NAME="Maryam Haddad" ROLE=billing`
   (the address comes from `.env` `DEMO_SENDER_EMAIL`; a plain name, no personal address on
   screen: pinned item 13).
4. `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1` again
   - Expect: INV-2026-0076 resumed → `step 3 drafted (template, model_error:unavailable)` →
     `await_decision`.
5. Browser as **priya** (analyst) → Collections → the case: the final-notice draft, "needs a
   controller's approval"; **Approve reminder is greyed out** with the reason ("A final notice
   needs a controller's approval…"). **Reject reminder is greyed out too**, with the same
   sentence (the API refuses it with the same 403; fixed 2 Dec: it looked enabled).
   The case shows **Days overdue "30 (as of 15/11/2026)"**: the scan's date, not the real
   today (fixed 2 Dec).
6. As **omar** (controller): optionally **Edit** a sentence → the amber "Edited by omar" badge;
   then Omar can't approve his own edit (maker-checker) → **sara** approves. Sara sees
   **"What omar changed"**: the draft → the edit, word by word (added words green, removed
   struck through). An edit that breaks a check (a doubled sentence, another amount, a
   threat…) shows the reason in red and Approve stays greyed out (422 `edit-fails-checks`)
   until it is edited again. (Without an edit, Omar approves directly.)
7. `make collections-scan TENANT=rimalcrest TODAY=2026-11-15 NO_MODEL=1` → `sent? sent`; the
   `.eml` under `var/sent_mail/…`; the case `Active`, last step `3 · Final notice`, next action
   **30 Nov 2026**; the timeline: opened → paused → resumed → drafted → "message approved by
   sara (final approval)" → sent ("reminder step 3: final notice" names the reminder step).
8. `make collections-scan TENANT=rimalcrest TODAY=2026-11-30 NO_MODEL=1` → INV-2026-0076
   `done call_customer`: the case `Stopped (call customer)`, a **controller** task "Call the
   customer about invoice INV-2026-0076: 45 days overdue…", no email.
9. **Abu Dhabi Hospitality** (only when the CRM is connected and its hold is **active**:
   `make crm-sync TENANT=rimalcrest`): its cases show `Paused: a sales hold (open CRM deal)`;
   releasing the hold (Needs a person → Release, Omar) and scanning again resumes them.
10. Settings (admin) → **Reminders**: the four days and the pre-due switch; try firm = 30 →
    "The days must be strictly increasing…".

## What to say
- The model only writes the wording; **code checks every number, date, IBAN and word** before a
  person sees it, and the reviewed template replaces any draft that fails.
- Nothing is sent without a person; the final notice needs a controller; the send re-checks
  the allowlist, the caps and the pauses at the last moment.
- A dispute, a sales hold or a promise to pay pauses the case, with the reason on screen.
