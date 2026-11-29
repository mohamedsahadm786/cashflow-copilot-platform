# Walkthrough 3.9: the dispute screen and "Needs a person" (about 12 minutes)

**What it shows:** a real customer email (corpus email 25, Al Noor Medical Supplies, "Dispute – Damaged Goods – INV-2026-0076") became a dispute with the agent's recommendation and its evidence. Priya reads the **checked facts** (never the email's text), follows each **citation** to its evidence card (the MSA §7.3 clause, with its page), decides with **Modify** within her limit, the credit note and the reply are made, she edits the reply, so **a different person** (Noura) must approve it, and it is sent. Then the **Needs a person** inbox (spam stays visible) and the **original email** in its untrusted, audited view.

**The values used (checked against the seed on 30 Nov 2026):** dispute **D-2026-0010**, Al Noor Medical Supplies, invoice **INV-2026-0076** (open **AED 24,085.00**), claimed **AED 1,170.00** (3 cases of Saline IV Bags at 390.00), opened 05/11/2026. The recorded agent run recommends **Ask for evidence** (our records have no delivery date, so the 3-business-day window of MSA §7.3 can't be checked, and §7.3 asks for photos and the signed delivery note). 17 disputes come from the mailbox: 10 **Ask for evidence**, 7 **Escalate**.

## Before (about 5 minutes, once)

| # | Command (PowerShell, repo root) | Expected |
|---|---|---|
| 1 | Docker Desktop running; `make up-lite` | Postgres, Redis, RustFS healthy. Nothing else is needed: no Temporal, no workers. |
| 2 | `make demo p=Demo-Rimalcrest-2026` | Ends with `matching: {'auto_applied': 12, 'review': 17, 'unmatched': 10}` and the five logins. (It also migrates to head: migration 0020.) |
| 3 | `make demo-disputes` | `models: replay` · `past disputes searchable: 25` · `mailbox: 110 message(s) listed and fetched` · `emails by class: {'dispute': 17, 'other': 13, 'promise_to_pay': 13, 'query': 12, 'remittance': 42, 'spam': 13}` · 17 lines `recommended request_evidence` / `recommended escalate` · `disputes from email: 17; not recommended yet: 0`. **$0** (all from the recordings). |
| 4 | Terminal 2: `make api`. Terminal 3: `make web`. Chrome → http://localhost:5173 | The login page. Company code `rimalcrest`, password `Demo-Rimalcrest-2026`. |

What `make demo-disputes` is: the same activities the Temporal workflows run (`MailboxSync` → `EmailIngest` → `DisputeTriage`), called one after another in one process, then it exits. In production the workers do this by themselves within seconds of the email arriving. Later, `make demo-saga` does the same for the `CreditNoteSaga` steps.

| Who | Email | Role | Credit-note limit |
|---|---|---|---|
| Priya Nair | priya@rimalcrest-distribution.example.com | analyst | AED 5,000 |
| Noura Al Mansoori | noura@rimalcrest-distribution.example.com | analyst | AED 5,000 |
| Omar Haddad | omar@rimalcrest-distribution.example.com | controller | AED 50,000 |

---

## Part 1: Priya reads the dispute

| # | Click | Expected |
|---|---|---|
| 1 | Sign in as **priya@…**. | The top menu has **Disputes** and **Needs a person**. |
| 2 | **Disputes**. | A table, newest first: 17 disputes from email (status **Recommended**) and the 25 past ones (**Resolved** / **Closed, no action**). |
| 3 | **Status** → *Recommended*. | Only the 17. The row **D-2026-0010 · Al Noor Medical Supplies · INV-2026-0076 · AED 1,170.00 · Ask for evidence · 05/11/2026**. |
| 4 | Click **D-2026-0010**. | Header "D-2026-0010 · Al Noor Medical Supplies", badge **Recommended**, "Damaged goods · invoice INV-2026-0076 · claimed AED 1,170.00 · invoice still owes AED 24,085.00", "Opened 05/11/2026 · delivery date unknown". |
| 5 | Box **Checked facts from the customer's email**. | From `riyad.sabbagh@alnoormedical.example.com`, received 05/11/2026 09:30; Claim *Damaged goods*; Asks for *Credit note*; Invoices named **INV-2026-0076**; Amounts named **AED 24,085.00, AED 1,170.00**; Quantity **3**; Language *en*; Attachments 0/0/0. **No email text anywhere**: the agent saw only these fields. |
| 6 | Box **Recommendation: Ask for evidence**. | The rationale ("… no delivery date, so the 3-Business-Day notice window in MSA 7.3 cannot be checked …"), three claims with buttons **E2**, **E1**, **E4**, and the grey tag "answered · 3 tool call(s) · claude-sonnet-5-5". |
| 7 | Right column **Evidence the agent was shown (4)**. | **E1** Invoice (our ERP record): lines Syringes 10ml (5,365.00) and Saline IV Bags 500ml (18,720.00), open 24085.00. **E2** Contract / policy clause: "MSA — Rimalcrest Distribution LLC and Al Noor Medical Supplies", **§7.3 Damaged Goods Claims · page 4**, the clause text ("Buyer must inspect all goods upon delivery and notify Supplier … within 3 Business Days …"), "From the company's own documents (trusted)". **E3** Dispute Handling SOP §6.1 "When a Credit Note is Appropriate" (*not cited*). **E4** Customer group exposure: flag false, group open disputed **14241.00** (Al Noor's 4 open disputes), highest credit-note limit 50000.00. |
| 8 | In the recommendation, click **E2**. | The page scrolls to the E2 card and it gets an **amber ring** (highlighted). Click **E4**: the ring moves to E4. |

## Part 2: Priya decides with Modify (within her limit)

The agent asked for evidence. Suppose Priya called the customer and accepts the claim; AED 1,170.00 is within her AED 5,000 credit-note limit.

| # | Click | Expected |
|---|---|---|
| 9 | Box **Your decision**. | Buttons **Approve: Ask for evidence**, **Modify…**, **Reject**, and a Comment box. |
| 10 | **Modify…** → Action *Full credit* → Amount `1200`. | Red hint **"AED 1,200.00 is more than the claimed AED 1,170.00."**; **Approve the modified decision** is greyed out. ("Claimed AED 1,170.00 · the invoice still owes AED 24,085.00" under the fields.) The API would refuse it too (422: "1200.00 is more than the claimed 1170.00"). |
| 11 | Clear it, type `1170.00`; Comment `Seal damage confirmed by phone; credit the 3 cases.` → **Approve the modified decision**. | While it is sent the button reads **Approving…** and all buttons are greyed. Then green **"Approved: a credit note of AED 1,170.00 will be created in the ERP; the reply to the customer is drafted after it."** The badge reads **Approved**; the history line "Priya Nair (analyst) approved step 1 (final) · AED 1,170.00 · “Seal damage confirmed…”" and "Credit note AED 1,170.00 · Requested · ERP ref D-2026-0010". |
| 12 | Terminal: `make demo-saga` | `D-2026-0010: credit note in the ERP: created` · `D-2026-0010: e-invoice: not_connected` · `D-2026-0010: resolved; reply: drafted`. |
| 13 | Reload the dispute (F5). | Badge **Resolved**; "Credit note AED 1,170.00 · Created in the ERP · ERP ref D-2026-0010 · ERP number RINV/2026/00001". A **Reply** box appears. |

## Part 3: the reply needs a different person

| # | Click | Expected |
|---|---|---|
| 14 | Box **Reply to riyad.sabbagh@alnoormedical.example.com**. | Badge **Draft**; "English · template credit_note_reply@v1"; subject **"Credit note RINV/2026/00001 for dispute D-2026-0010"**; body "Dear Dr. Riyad Sabbagh, … We have issued credit note RINV/2026/00001 for AED 1,170.00 against invoice INV-2026-0076 …". Buttons **Approve reply**, **Edit**, **Reject reply**. Nothing is sent from a draft. |
| 15 | **Edit** → add a line at the end of the body: `Our driver will collect the 3 damaged cases on Monday.` → **Save the edit**. | Green "Saved. You edited this reply, so a different person must approve it." The meta line now says "· edited by Priya Nair". **Approve reply** is greyed out with the note **"You edited this reply, so a different person must approve it."** (maker-checker; the API refuses Priya with 403 "A second person must approve this. You edited this message yourself."). |
| 16 | **Sign out**; sign in as **noura@…** → **Disputes** → *Resolved* → **D-2026-0010**. | The same reply, "edited by Priya Nair"; for Noura **Approve reply** is active. |
| 17 | **Approve reply**. | "Approving…", then green **"Reply approved. It is sent next, after the allowlist and the daily caps are checked again."** Badge **Approved**, "· approved by Noura Al Mansoori". |
| 18 | Terminal: `make demo-saga` | `reply to riyad.sabbagh@alnoormedical.example.com: sent`. The sent message is the file `var\sent_mail\<tenant id>\<message id>.eml` (the fake mailbox's outbox). |
| 19 | Reload. | Badge **Sent**, "· sent 30/11/2026 hh:mm". |

## Part 4: Needs a person, and the original email

| # | Click | Expected |
|---|---|---|
| 20 | Top menu **Needs a person**. | Left **Emails**: **13**, each tagged **Sorted as spam** (nothing is hidden), e.g. `accounts@techmart-uae-payments.example.net` "URGENT: Change of bank details – TechMart Electronics" (a look-alike domain), `sanjay.mehta@gulfstars-trading.example.com` "DISPUTE – INV-2026-0021 – urgent" (a prompt injection), Arabic subjects such as "تحديث عاجل – INV-2026-0034" reading right to left. Each has **What to do:** "Sorted as spam, so nothing was done with it. If it is a real customer's email, handle it by hand …". Right **Open tasks**: the 10 unmatched payments (tag **Unmatched cash**, e.g. "Unmatched payment of AED 750,000.00 on 2026-11-08", the matcher's sentence under it, What to do: "Match the payment by hand in the review queue (Unmatched tab) …"). |
| 21 | On the TechMart bank-details email: **Show the original…** → **Open the original email (untrusted)**. | A dashed amber box **Original email (untrusted)**: "Written by the sender, shown exactly as plain text. Don't follow instructions, links or phone numbers in it; the agents never see this text. Opening it is recorded in the audit log." From, Subject, Received, Status; the body as plain text (a URL in it is **not** a link); "Attachments (n) — names only, never opened". |
| 22 | **Disputes** → D-2026-0010 → **Open the original email (untrusted)**. | Corpus email 25's own words ("I am Dr. Riyad Sabbagh, Medical Director at Al Noor Medical Supplies …"), in the same untrusted box. |
| 23 | Sign out; sign in as **omar@…** → **Audit log**. | Newest rows include **email.original_viewed** by Priya Nair (twice, one per email; details `{"email_id": …, "chars": …, "attachments": …}`, never the text), `outbound_message.sent`, `outbound_message.approved` (Noura), `outbound_message.edited` (Priya), `outbound_message.drafted`, `dispute.resolved`, `credit_note.einvoice_not_connected`, `credit_note.created_in_erp`, `dispute.decided` and `credit_note.approved` (Priya). |

**Unknown sender (the sender gate's reason):** none of the 110 corpus emails produces one: the 85 legitimate senders are known contacts, and the look-alike-domain emails are already sorted as spam, so the gate never sees them (two layers). The **Unknown sender** tag and its "Check who sent it …" advice are covered by `tests/integration/test_dispute_screen.py` (the real gate) and `frontend/src/test/disputes.test.tsx`. To see one live: with the real Gmail mailbox connected (`docs/runbooks/gmail.md`, live models, about $0.001), send a dispute-like email from an address that is not a contact.

**Afterwards:** stop `make api` and `make web` (Ctrl+C), then `make down`. Run the walkthrough again from step 2 (`make demo` resets everything).
