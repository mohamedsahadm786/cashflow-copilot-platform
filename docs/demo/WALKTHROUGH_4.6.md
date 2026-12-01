# Walkthrough 4.6: the AR dashboard — notes for the live run

**Status:** written with the build (1 Dec 2026), **not rehearsed yet**. The first live run
fixes these notes to what the screen really shows. **$0** (no model call: the dashboard is
SQL only).

**The story:** Omar Haddad (controller at Rimalcrest) signs in and lands on the dashboard
(analysts like Priya still land on the review queue). In one screen he sees how long
customers take to pay (DSO), how much is owed and overdue, how old it is, who owes the most,
how much of the incoming cash the system applied by itself, and what is waiting for a person.
Every number says what it means ("Definition") and links to the page behind it.

## Setup (laptop, one thing at a time)
1. Docker Desktop → `make up-lite` → `make demo p=Demo-Rimalcrest-2026` (rules-only bank
   matching: 12 applied automatically, 17 for review, 10 unmatched).
2. Two PowerShell windows: `make api` and `make web`.
3. Browser → http://localhost:5173 → sign in as **omar** (controller) → you land on
   **Dashboard**. Then open **http://localhost:5173/dashboard?as_of=2026-11-10**: the corpus's
   "today" (`corpus/CORPUS.json` → `as_of_date`). Without `?as_of` the page uses today in the
   UAE, so every invoice is older and the cash window (30 days) moves past the corpus's
   payments.

## Expected values for `as_of = 2026-11-10` (computed from the corpus, 1 Dec 2026)
How: `corpus/odoo_seeds/invoices.json` (100 invoices; 9 paid in the ERP) minus the 12 payments
rule R1 applies during `make demo` (the cash eval's decisions, `evals/cash/run.py`, which
BUILD_LOG #017 shows equal the database's), bucketed at 10 Nov 2026. The integration test
`test_dashboard.py::test_every_number_equals_independent_sql` checks the same numbers against
independent SQL in CI.

**Tiles**

| Tile | Expected | Depends on `make demo`'s bank matching? |
|---|---|---|
| DSO | **123.6 days** = 11,700,011.00 ÷ 8,516,176.00 × 90 (53 invoices issued 13 Aug – 10 Nov) | yes (the AR) |
| Total AR | **AED 11,700,011.00**, 79 open invoices | yes |
| Overdue AR | **AED 8,565,689.00**, 59 invoices past due | yes |
| Auto-apply rate (last 30 days) | **30.8%**: 12 of 39 by rule R1 · 17 of 39 waiting (43.6%) · 10 of 39 unmatched (25.6%) | yes, entirely |

DSO is high on purpose: the demo data is a collections story (59 of 79 open invoices overdue).
It is the honest result of the standard formula, not a bug.

**Aging bars (AED)**

| Bucket | Amount | Invoices |
|---|---|---|
| Current (not yet due) | 3,134,322.00 | 20 |
| 1-30 days | 3,411,114.00 | 23 |
| 31-60 days | 2,372,352.00 | 17 |
| 61-90 days | 1,624,103.00 | 12 |
| 90+ days | 1,158,120.00 | 7 |
| **Total** | **11,700,011.00** | **79** |

**Top 10 overdue customers** (all 10 corpus customers have something overdue)

| # | Customer | Overdue (AED) |
|---|---|---|
| 1 | Dubai Fashion Mart | 2,484,960.00 |
| 2 | Abu Dhabi Hospitality Group | 1,718,600.00 |
| 3 | TechMart Electronics LLC | 1,142,759.00 |
| 4 | Oasis Building Materials | 893,150.00 |
| 5 | Sharjah Industrial Supplies | 568,690.00 |
| 6 | Emirates Retail Holdings | 556,000.00 |
| 7 | Al Rahma Foodstuff LLC | 411,055.00 |
| 8 | Gulf Stars Trading Co. | 339,675.00 |
| 9 | Nova Logistics FZE | 240,080.00 |
| 10 | Al Noor Medical Supplies | 210,720.00 |

Clicking a name opens **Invoices** for that customer only.

**Cash application (value dates 12 Oct – 10 Nov):** all 39 corpus credit lines fall in the
window (26 Oct – 10 Nov): applied automatically (R1) 12 · approved by a person 0 · matched by
hand 0 · waiting 17 · unmatched 10 · not customer payments 0. The last one stays 0 after
`make demo`: only the AI step (not run by `make demo`) marks a credit as a refund. After you
approve one in the review queue, "Suggested, approved by a person" goes to 1 and "waiting" to
16: the rate's denominator does not change.

**Waiting for a person (live, not as of)**

| Row | After `make demo` | Changes with |
|---|---|---|
| Payment matches waiting for approval | 17 (oldest: hours since `make demo` ran) | approvals in the review queue |
| Reminder drafts | 0 | `make collections-scan` (4.1) |
| Dispute replies | 0 | `make demo-disputes` + a decision (3.9) |
| Dispute recommendations | 0 | `make demo-disputes` (3.9) |
| Emails that need a person | 0 | `make demo-disputes` (the fake mailbox) |
| Open tasks | at least **Unmatched cash 10** | everything above; a CRM connection adds sales holds |

**Status breakdowns:** disputes = the 25 past disputes (**Resolved 24, Closed, no action 1**);
collection cases and e-invoices are empty until `make collections-scan` /
`make einvoice-submit`. **Note:** e-invoices submitted today are outside a 10 Nov window; to
see them, open the dashboard without `?as_of` (then the AR figures move to today's ages).

## Steps (one per reply in the live run)
1. Sign in as omar → the address is `/dashboard` (a controller's first page). Sign out, sign
   in as priya → `/queue` (an analyst's first page stays the same).
2. Open `/dashboard?as_of=2026-11-10` → the "As of 10/11/2026 (UAE)" line; compare the four
   tiles with the table above.
3. Open "Definition" under DSO → the formula and the as-of date; the window and the inputs
   are written under the number.
4. Aging: read the five bars; each has its amount and invoice count written out.
5. Click "Dubai Fashion Mart" → Invoices, that customer only.
6. Back → click "Review queue" under the auto-apply tile → the queue (17 for review).
   Approve one (step 1 + step 2 if dual approval applies) → back to the dashboard → the split
   changes, the rate's denominator does not.
7. Check the "Waiting for a person" table and the open tasks, then the status boxes.

## What could differ on the day
- If the eval and the database ever disagree on a line, the database wins: compare with the
  Invoices page and the review queue counts (`GET /bank-lines/counts`).
- Customer names come from `corpus/master_data.json` (via the ERP sync).
