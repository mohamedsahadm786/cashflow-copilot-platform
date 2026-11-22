# The bank file: what arrives, where the note comes from, how the tenant is known

> Part of the 2.4b learning set (`docs/learn/eval/`). Real demo file: `corpus/bank_statements/statement_2026-11-04.mt940`. Code: `bankfiles/` (parsers, `ingest.py`), `connectors/bank/folder.py`, `workflows/schedules.py`.

## The picture (correct)
One bank account → **one file per day** → **every** transaction of the last 24 hours, **debits and credits** → **one transaction = one line**.

## The cast
| Name | Example value | What it is |
|---|---|---|
| Rimalcrest's account | `AE070330000110123456001` | The tenant's bank account (it has 3) |
| The day's file | `statement_2026-11-04.mt940` | What the bank delivers for that day |
| SFTP | a folder on a server | Only the **delivery pipe**: it doesn't read or add anything |
| Reference text | `TT TRF - TechMart Electronics - INV-2026-0008` | The note **the payer typed** when sending the money |
| ERP (Odoo) | 100 invoices | Where the **invoices** come from: **not** the bank file |

## A real demo file (shortened)
```
:25:AE070330000110123456001/AED          ← which account
:60F:C261104AED1234567,89                ← opening balance
:61:...C42387,00     :86:TT TRF - TechMart Electronics - INV-2026-0008   ← credit (money IN)
:61:...C63680,00     :86:TT TRF - Gulf Stars Trading - INV-2026-0015     ← credit
:61:...C168696,00    :86:TT TRF - Al Rahma Foodstuff - INV-2026-0023     ← credit
:61:...C78500,00     :86:Payment AED 78500                               ← credit, NO invoice named
:61:...D45000,00     :86:SUPPLIER PMT - ARABIAN PACKAGING LLC            ← debit (money OUT)
:61:...D12750,00     :86:SUPPLIER PMT - AL MADEENA TRANSPORT             ← debit
:61:...D8200,00      :86:SUPPLIER PMT - GULF PRINT & PACK                ← debit
:61:...D250,00       :86:MONTHLY MAINTENANCE FEE OCT 2026                ← debit (bank fee)
:62F:C261104AED1521630,89                ← closing balance
```
`C` = credit, `D` = debit.

## Where the note comes from
1. TechMart's accountant opens **TechMart's own** online banking → transfers AED 42,387 → types `INV-2026-0008` in the remarks box.
2. TechMart's bank → sends the money **plus the remark** → Rimalcrest's bank.
3. Rimalcrest's bank → writes the day's file and **copies the remark exactly** into `:86:`.
4. The bank → puts the file on SFTP (or a person downloads it from online banking and **uploads** it to us: common for mid-market companies without a direct bank link).
5. We → save each line as one row in `bank_lines`.

The note is typed **by a human at the paying company**: it can have typos, no number at all, or even an attack ("ignore previous instructions…"). That's why it is **untrusted**.

## Cash from the bank, invoices from the ERP
```
bank file (the cash) ──┐
                       ├──► matching: "this cash paid that invoice"
ERP (the invoices) ────┘
```

## The stored row (`bank_lines`, line 1)
| column | value |
|---|---|
| value_date | 2026-11-04 |
| amount | 42,387.00 |
| direction | `credit` |
| reference_text | `TT TRF - TechMart Electronics - INV-2026-0008` |
| status | `new` → after matching `auto_applied` |

Debits are stored too (status `ignored`) but **never matched**: money paid out can't pay a customer's invoice.

## What the "300 lines" of 2.4b are
**Not files and not a day's statement: a question paper.** 300 **credit** lines, each one a line the rules can't decide; the answer options are the same 100 Rimalcrest invoices; each question is marked on its own.
| Choice | Why |
|---|---|
| Credits only | Debits never go to matching |
| Hard ones only | Only those reach the AI, which is what's being tested |
| Each on its own | In a real day, one payment changes what's open for the next; separate questions keep the marking fair |
| Invented | The demo files have only 10 hard credit lines in total |

## How a shared worker knows which tenant it's working for
Workers are **shared** by all tenants and remember none. Every task carries a **label** with the tenant id.
1. Tenant joins → `ensure_schedules()` creates `T-7a1:sched:bank-poll` (every 10 min, up to 60 s random delay) with the fixed input `{tenant_id: T-7a1, slug: rimalcrest}`.
2. It fires → a workflow `T-7a1:bank-poll-…` → a task with the label on a **shared queue**.
3. **Any free worker** takes the next task (whichever tenant) → reads the label → opens **only** that tenant's folder or SFTP login.
4. Loading → `tenant_transaction(T-7a1)` → rows with `tenant_id = T-7a1`; RLS refuses rows for another tenant.
5. The raw file → S3 `tenants/T-7a1/bank/…`.

| Misunderstanding | Reality |
|---|---|
| 10 pollers do tenants 1–10, then 11–20 | Each tenant's timer fires on its own; any free worker takes the next task |
| The worker knows the tenant | It reads the tenant id from the task's input |

## A gap found while learning → built in phase 2.4c (22 Nov 2026)
The loader checks only that the `:25:` IBAN **looks** valid, not that it is **one of this tenant's accounts**. A misrouted bank file or a wrong manual upload would load another company's money as Rimalcrest's: wrong cash numbers, wasted tasks, a possibly approved wrong match, a privacy leak. A wrong **automatic** payment is rare (R1 needs number + amount + payer to agree), but the wrong data is not. **Built (2.4c, PR #35):** a `tenant_bank_accounts` table (forced RLS); `ingest_bank_file` checks the statement's IBAN before storing anything; an unregistered one → nothing stored, an audit row, one open task for the tenant admin, and `UnknownBankAccountError` (the upload answers 422 with the IBAN masked `AE55…9123`; the folder poll moves the file to `rejected/`). It fails closed: a tenant with no registered account loads nothing. Odoo makes the same check on statement import.

## Mind map
```
payer types note → payer's bank → our bank writes 1 file/day (debits + credits) → SFTP or upload
→ shared worker reads the task's tenant label → that tenant's folder → bank_lines (credits matched, debits ignored)
the 300 = a question paper of hard credit lines │ 2.4c: refuse files for accounts the tenant doesn't own
```
