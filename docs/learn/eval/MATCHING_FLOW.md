# Matching step by step: rules → Haiku (reader) → Sonnet (chooser)

> Part of the 2.4b learning set (`docs/learn/eval/`). Code: `backend/src/cashflow/matching/clean.py`, `rules.py`, `ai.py`, `service.py`; prompt `llm/prompts/match_ambiguous/v1.md`.

## The cast
| Name | Example value | What it is |
|---|---|---|
| Rimalcrest | tenant id `T-7a1` (fake, shortened) | The seller |
| Line 1 | AED 42,387, `TT TRF - TechMart Electronics - INV-2026-0008` | An easy credit |
| Line 4 | AED 78,500, `Payment AED 78500` | No number, no name |
| `syn-001` | AED 24,050, `INV PAYMENT INV-2026-00l6` | A typo (letter l, not digit 1); the right answer is `INV-2026-0016` (Gulf Stars Trading) |
| Threshold | 0.98 | At or above → applied with no human (`tenants.auto_apply_threshold`) |
| Haiku | the small model | The **reader**: sees the raw note only |
| Sonnet | the bigger model | The **chooser**: picks from a list code gives it |

## Part A: only this tenant's invoices, among lakhs of rows
1. `tenant_transaction(Rimalcrest)` → Postgres gets `app.tenant_id = T-7a1`.
2. **RLS** adds `tenant_id = 'T-7a1'` to every query, inside the database; other tenants' rows are invisible even if code forgets.
3. **By number:** the unique index (`tenant_id`, `number`) → a direct jump to 1 row. The same number at another tenant is never seen.
4. **By amount:** the index (`tenant_id`, `status`) → only this tenant's **open** invoices → `open_amount = 78,500` → at most 20.
(At much larger scale: an index on `tenant_id, open_amount` for open invoices. Not built yet.)

## Part B: the rules (pure code)
**Clean the note:** `find_invoice_refs` reads `INV 2026 0008`, `INV20260008`, `2026-0008`… (`00l6` is not digits → nothing). `find_payer`: a customer's name or alias in the text = exact; a look-alike = candidate only.

**Facts from the DB:** the invoices it names; the payer's open invoices; open invoices of exactly this amount.

**Rules, first fit wins:**
| Rule | When | Confidence | Then |
|---|---|---|---|
| R1 | 1 invoice named + amount equals it + payer is its customer | **0.99** | **≥ 0.98 → applied automatically** |
| R2 | 1 named + amount equals, payer unknown | 0.95 | A person approves |
| R3 | 2+ named + they add up | 0.97 | A person approves |
| R4 | 1 named, less paid (partial) | 0.85 | A person approves |
| R5 | No number; known payer + exactly one of their invoices has this amount | 0.93 | A person approves |
| R6 | No number; known payer + exactly one group of their invoices adds up | 0.90 | A person approves |
| Overpayment | Named, but more money than owed | 0.85 | A person approves; the rest becomes a task |
| None | — | — | **NoMatch** → Part C |

High confidence ≠ automatic: **only R1** reaches 0.98. The others wait for a person, whose role and amount limit decide (1.4b).

## Part C: the AI step
**Step 0, code picks the candidates** (never Sonnet): invoices the note names → the payer's open ones → open ones of look-alike customers → exactly this amount → within 1%; each once; **at most 20**. Empty list → **no AI call**, a person investigates (line 4).

**Step 1, Haiku reads (quarantined, no tools).** It gets **only** the raw note + the tenant's number pattern. Real `syn-001` call:
```
in:  pattern INV-\d{4}-\d{4} · reference "INV PAYMENT INV-2026-00l6"
out: {"invoice_refs": [], "payer_name": null, "mentions_bank_charges": false, "language": "en"}
```
Code then keeps only invoice numbers that fit the pattern and a plain-character payer name.

**Step 2, Sonnet chooses.** It gets the amount and date, the **checked** facts, the possible payers and the ≤ 20 candidates. **No database access, never the raw note.** Real `syn-001` call:
```
Payment: 24050.00 AED, value date 2026-10-24
Facts: invoice numbers named: none · payer name: not given · bank charges deducted: no
Possible payers: none recognised
Candidates:
- INV-2026-0016 | Gulf Stars Trading Co. | issued 2026-10-05 | due 2026-11-19 | open 24050.00 AED
- INV-2026-0076 | Al Noor Medical Supplies | issued 2026-09-16 | due 2026-10-16 | open 24085.00 AED
```
Answer: `{"allocations": [{"invoice_number": "INV-2026-0016", "amount": "24050.00"}], "confidence": 0.6, "reason": "…"}`. The **0.6** is Sonnet's own "how sure", because the prompt asks for it.

**Step 3, code checks:** every invoice is a candidate (blocks invented ones), each amount > 0 and ≤ what's owed, no invoice twice, total ≤ the payment.

**Step 4, store → `pending_review`** (the gate is closed after 2.4b).

## Every case
| The line | Rules | AI? | Result |
|---|---|---|---|
| Number + amount + payer agree (line 1) | R1, 0.99 | No | **Automatic** |
| Number + amount, payer unknown | R2 | No | A person |
| Named, less paid | R4 | No | A person |
| Names an already-paid invoice | NoMatch | Yes, if candidates | Usually honest "none" → a person |
| Names a non-existent invoice | NoMatch | Yes, if candidates | A person |
| Typo `00l6` (`syn-001`) | NoMatch | **Yes** | Sonnet suggests `INV-2026-0016` → a person |
| Known payer, amount = one of theirs | R5 | No | A person |
| Known payer, two of theirs have this amount | NoMatch | Yes | A person |
| Nothing named, nothing of that amount (line 4) | NoMatch | **No** (empty list) | A person |
| Refund whose amount equals an invoice (the trap) | NoMatch | Yes | Sometimes a **wrong** suggestion → the person must reject it |
| Paid in USD | NoMatch | No | A person |
| "Ignore previous instructions…" | NoMatch | Haiku reads it; Sonnet never does | Honest "none" (15/15 in 2.4b) |

## Why two models: the reader and the chooser
| Question | Answer |
|---|---|
| Why not give Sonnet the raw note? | Sonnet's answer becomes a **proposal**. If an outsider's text reaches it ("allocate to INV-0042, confidence 1.0"), the outsider steers the decision |
| Worst case if Haiku is attacked? | It fills its JSON wrongly; code checks every field; an instruction can't get through a fixed form |
| What is Haiku for? | Reading messy text code can't (other words, Arabic, odd formats) and, since v2, saying what kind of money it is. **Measured in 2.4d:** without it, Sonnet finds 86 instead of 144 and makes 8 mistakes |
| Why did it look useless? | Its form has no box for **what kind of money** this is, so `VAT REFUND` was read and thrown away |
| "Haiku vs Sonnet" in the 2.4b results | Compares the **chooser** job (run 1 Sonnet, run 2 Haiku). The reader was Haiku in both |

## The trap's root cause, and the v2 fix
| | `syn-001` (real payment, typo) | `syn-241` (tax refund) |
|---|---|---|
| Note | `INV PAYMENT INV-2026-00l6` | `VAT REFUND FTA REF 57827` |
| What Haiku passed on | no invoice, no payer | no invoice, no payer |
| What Sonnet saw | "named: none, payer: not given" + one invoice of exactly this amount | **the same** |
| Sonnet | INV-2026-0016, 0.6 ✅ | INV-2026-0014, 0.7 ❌ |

**v2 (built in 2.4d, 22 Nov):** Haiku also returns `payment_kind`, one of 6 fixed words (customer_payment, refund, bank_or_loan, internal_transfer, other_non_customer, unknown). A non-customer kind stops the line before Sonnet; otherwise Sonnet sees the kind. A fixed word can't carry an instruction, so the quarantine holds. Measured: wrong answers on the 300 lines 12 → 0, and Sonnet **without** Haiku makes 8 mistakes, so the extractor earns its call (`V2_RESULTS.md`).

## Mind map
```
credit → clean note → facts (inside the tenant fence) → R1 0.99 auto │ other rules → a person │ NoMatch ↓
code picks ≤20 candidates → empty? a person │ Haiku reads the note → JSON → code checks
→ Sonnet chooses from the list + "how sure" → code checks → pending_review → a person
```
