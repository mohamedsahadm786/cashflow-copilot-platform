# PINT AE and UAE e-invoicing: research notes (phase 0.3)

Researched 10 Nov 2026. **Rechecked on the official pages on 1 Dec 2026 (phase 4.3, ADR-029):** the corrections are marked **(4.3)** below.
- **Sources:** the official Peppol documentation (docs.peppol.eu) plus specialist and vendor sources; links at the end.
- **Confidence:** marked per point. ✅ = official Peppol page; 🟡 = several secondary sources agree; ⚠️ = single or conflicting source.
- **Before anything is published or sold:** recheck against the MoF / FTA portals.

---

## 1. The main question: does UAE e-invoicing tell us when an invoice is PAID?

**Answer: no, not reliably.** That keeps our bank-statement matching at the centre of the product.

There are **two different status messages** in Peppol, and they are easy to confuse:

| | **MLS (Message Level Status)** | **Invoice Response** (business level) |
|---|---|---|
| What it says | "Your invoice **file** arrived and passed / failed validation" | "The **buyer** has accepted / queried / rejected / paid this invoice" |
| Who sends it | The buyer's ASP (corner 3) → the supplier's ASP (corner 2). The FTA (corner 5) also confirms the tax data | The buyer (corner 4), through its ASP |
| Codes | **AB** delivered to the buyer's side without confirmation, **AP** delivered with confirmation, **RE** rejected (not conformant, or the delivery failed), with a reason: **BV** business rule violation (fatal), **BW** (warning), **FD** failure of delivery, **SV** syntax violation. **(4.3)** ✅ MLS 1.0.0, 22 May 2025: https://docs.peppol.eu/edelivery/specs/mls/v1.0.0/mls/spec/ | **AB** acknowledged, **IP** in process, **UQ** under query, **CA** conditionally accepted, **RE** rejected, **AP** accepted, **PD** paid |
| Profile ID | `urn:peppol:edec:mls` (customization `urn:peppol:edec:mls:1.0`), UBL 2.1 ApplicationResponse | Peppol BIS Invoice Response 3.x |
| Used in the UAE? | ✅ **Yes, part of the mandated 5-corner (DCTCE) flow** 🟡 | ⚠️ **Not confirmed as mandatory.** SAP's analysis says it is unclear whether buyers must send it |
| Payment info? | **None** | **PD = the buyer has *initiated* payment.** That isn't money in the bank, and only if the buyer bothers to send it |

**Conclusions for the product:**
1. **Bank-statement matching stays the source of truth for "paid".** Even a `PD` response only means "payment initiated", so a payment is confirmed only when the bank line arrives and matches. This confirms the product's core value: e-invoicing does *not* solve cash application.
2. **MLS `RE` is our "e-invoice rejected" signal** (lesson 05c, Scene 3). It's guaranteed to exist because it's part of the mandated flow.
3. **Invoice Response codes are free extra signals when present:**
   - `UQ` (under query) or a commercial `RE` → **open a dispute** automatically.
   - `PD` → **evidence** for matching ("this customer says they paid INV-x"). It raises a candidate's score, but never auto-applies by itself.
   - `AP` / `CA` → the buyer has approved it; useful for collections tone ("approved but not paid yet").
4. **Rules from Peppol to respect** ✅: after `RE` or `PD`, no further Invoice Response may be sent; `AP` may only be followed by `PD`; `PD` + reason `PPD` = partially paid.

## 2. What PINT AE is
- **The UAE's version of the Peppol invoice format:** based on Peppol BIS Billing 3.0 / PINT, written in **UBL 2.1 XML** 🟡.
- **Specification identifier** starts with `urn:peppol:pint:billing-1@ae-1` ✅ **(4.3)** (rule ALIGNED-IBRP-001-AE says "MUST start with"; the same for invoices and credit notes; self-billing is `urn:peppol:pint:selfbilling-1@ae-1`). `ProfileID` `urn:peppol:bis:billing` ✅.
- **Version (4.3): PINT AE Billing 1.0.4**, final, 2 Jun 2026 ✅ (https://docs.peppol.eu/poac/ae/pint-ae/specialized-release-notes/). Earlier: 1.0.3-hotfix (25 Mar 2026), 1.0.2 (8 Dec 2025), 1.0.1 (31 Jul 2025), 1.0.0 (10 Jun 2025).
- **Invoice kinds (4.3)** ✅: one identifier for all; the type code (IBT-003) tells them apart: 380 tax invoice, 381 tax credit note, 480 out of scope of tax ("commercial invoice"), 81 its credit note, 389 / 261 self-billing.
- **Mandatory (4.3)** ✅: 1..1 in the semantic model: IBT-001, 002, 003, 005, 023, 024, 106, 109, 110, 112, 115, 131 and the UAE fields BTAE-02 (transaction type, an 8-flag string in `cbc:ProfileExecutionID`, `00000000` = standard), BTAE-07, BTAE-08, BTAE-10. Rules make more mandatory: the **due date** when the amount due is above 0 (IBR-127-AE), the **seller TRN** on tax invoices (IBR-134-AE). A TRN is **15 digits** (IBR-132-AE). The **buyer TRN is not mandatory** in itself: a buyer TRN **or** a buyer identifier (IBR-135-AE). UAE endpoint scheme **0235** (the address is the 10-digit TIN).
- **Field count:** about 51 mandatory fields for a tax invoice, 49 for a commercial invoice ⚠️ (secondary; not recounted in 4.3). There are about 180 shared terms (`IBT-…`) plus about 22 UAE-specific terms (`BTAE-…`) ⚠️.
- **Official MoF documents:** "UAE Electronic Invoice Mandatory Fields V1.0" (23 Feb 2026) and the "Electronic Invoicing Guidelines" (v1.1, 1 Jun 2026) ⚠️. Download them in phase 4.3.

## 3. The 5-corner model (DCTCE)
```
C1 Supplier (our tenant, via its ERP) → C2 Supplier's ASP ──Peppol──▶ C3 Buyer's ASP → C4 Buyer
                                          │                              │
                                          └────────▶ C5 FTA ◀────────────┘   (tax data from BOTH ASPs)
MLS: C3 → C2 (→ C1);  FTA → C2 and C3 (tax data document status)
```
**Where we sit:** next to **C1**. We **receive** status from the tenant's ASP (C2) through a webhook or API. We never send e-invoices; the tenant's ERP and ASP do.

## 4. Code lists in PINT AE (from docs.peppol.eu, AE v1.0.1) ✅
`AETaxCat` (VAT categories), `UNCL1001` (invoice type subset), `UNCL4461` (payment means), `AE-TransType` (an **8-position 0/1 flag string**), `AE-FreqBill`, `AE-ItemType`, `AE-Exempt`, `AE-GoodsType` (reverse charge), `ISO4217` (currency), `EAS` / `ICD` (party identifiers), `UNCL5189` / `UNCL7161` (allowances and charges), `UNECERec20` (units).
**Exact code values aren't confirmed yet.** Fetch them from the code-list detail pages when writing the parser.

## 5. Fields we will use (phase 4.3 parser, `e_invoice_status` and `invoices`)
| Purpose | Field (PINT term, to confirm in 4.3) |
|---|---|
| Link to our invoice | Invoice number (IBT-001), issue date (IBT-002) |
| Document kind | Invoice type code (IBT-003, UNCL1001): invoice vs **credit note** |
| Credit note → original invoice | Preceding invoice reference (IBT-025) |
| Buyer identity | Buyer name, **buyer TRN** (VAT id), buyer electronic address |
| Money | Currency (IBT-005), total with VAT, amount due for payment (IBT-115) |
| Payment | Due date / payment terms, payment means code (UNCL4461), seller IBAN |
| Status | MLS ResponseCode (AB/AP/RE), StatusReasonCode, Description, DocumentReference |

## 6. Timeline (**(4.3) ✅ confirmed** on the MoF's Ministerial Decision 244/2025 PDF and the MoF news of 10 May 2026; ADR-029 has the URLs)
| Who | Appoint an ASP by | E-invoicing mandatory from |
|---|---|---|
| Businesses with revenue ≥ AED 50M | **30 Oct 2026** (moved from 31 Jul 2026 by an amendment to Ministerial Decision 244/2025) | **1 Jan 2027** |
| Businesses below AED 50M (**our mid-market target**) | **31 Mar 2027** | **1 Jul 2027** |
| In-scope government entities | 31 Mar 2027 | 1 Oct 2027 |

Also ✅ (4.3): the **pilot** and voluntary adoption start **1 Jul 2026**; B2C is excluded until a further decision. The amending decision's number is not given in the MoF news ⚠️.
**Penalties:** reported as AED 5,000 plus AED 5,000 a month (cap AED 50,000 in 12 months), Cabinet Decision 173/2026 ⚠️ (secondary, RSM; not confirmed officially).
**Sales angle:** large companies are live in **about 7 weeks**; the mid-market must choose an ASP within **about 5 months**. That's exactly when they're shopping and talking to ASPs, which is our channel window.

## 7. Changes made because of this research
- `BLUEPRINT.md` §5.3: `e_invoice_status` stores the **MLS code** (AB/AP/RE) and the reason code. A new optional table `invoice_responses` stores business-level codes (UQ/CA/RE/AP/PD) when the ASP forwards them.
- `BLUEPRINT.md` §22 question 2 is answered: **no reliable payment status; bank matching stays the truth.**
- **Product idea, ADR-worthy later:** `UQ` / commercial `RE` → auto-open a dispute; `PD` → matching evidence.

## 7b. Sample files (phase 0.5b)
`corpus/einvoices/` holds 10 PINT AE **invoice-shaped** UBL XMLs and their MLS replies: 7 AP, 1 AB, and 2 RE (a wrong buyer TRN → `BV`; a missing DueDate → `SV`). Invoice amounts in the corpus are **VAT-inclusive**, so the XMLs split them into net + 5% VAT.

**Checked in 4.3** (`backend/src/cashflow/einvoice/pint_ae.py`, `tests/unit/test_einvoice.py`): every sample is read, and our checks (identifiers, dates, TRNs, every total in exact cents) **predict the corpus MLS exactly**: the 2 RE samples fail (INV-2026-0016: the buyer TRN is not the customer's; INV-2026-0078: no due date, IBR-127-AE), the 8 others pass. **Not** the full official schematron: the samples lack BTAE-02/07/08/10 (mandatory in PINT AE 1.0.4) and use the TRN as the endpoint id, so they are fixtures for our checks, not certified documents. Our builder adds BTAE-02 (`00000000`) and, when no net + 5% VAT reaches a VAT-inclusive total exactly, the **payable rounding amount** (IBT-114): AED 24,085.00 = 22,938.10 + 1,146.91 − 0.01.

**A nuance found in 4.3:** MLS is about the *message* (did it conform, was it delivered). A buyer refusing an invoice because the TRN doesn't match **its** records is, strictly, a business-level answer (Invoice Response); the corpus (and our demo) model it as MLS RE / BV, which fits a TRN that fails a validation rule at the ASP.

## 8. Still open (check in phase 4.3)
- Does the UAE require buyers to send Invoice Responses, and do ASPs forward them to C1?
- ~~The exact UNCL1001 invoice-type codes and the meaning of each AE-TransType flag position.~~ **(4.3)** 380/381/480/81/389/261; flags in order: free zone, deemed supply, margin scheme, summary, continuous supply, disclosed agent, e-commerce, exports.
- ~~The latest PINT AE version~~ **(4.3) 1.0.4.** The official MoF field list PDFs: still to download and compare.
- Whether the UAE has its own MLS codes beyond AB/AP/RE and BV/BW/FD/SV (none found in 4.3).

## Sources
- Peppol BIS Invoice Response 3.2: https://docs.peppol.eu/poacc/upgrade-3/profiles/63-invoiceresponse/
- Invoice status codes (UNCL4343 subset): https://docs.peppol.eu/poacc/upgrade-3/codelist/UNCL4343-T111/
- PINT AE code lists (v1.0.1): https://docs.peppol.eu/poac/ae/v1.0.1/pint-ae/trn-invoice/codelist/
- UAE MLS explained (Taxilla): https://www.taxilla.com/blogs/uae-einvoicing-message-level-status-peppol-mls-guide
- Peppol message responses (ecosio): https://ecosio.com/en/blog/peppol-message-responses-a-helpful-guide/
- UAE 5-corner / DCTCE (Storecove): https://www.storecove.com/blog/en/architectural-blueprint-deconstructing-the-uae-dctce-5-corner-e-invoicing-model/
- SAP first insights on the UAE DCTCE: https://answers.sap.com/t5/technology-blogs-by-sap/first-insights-on-uae-einvoicing-what-you-need-to-know-on-the-uae-dctce/ba-p/13607564
- PINT AE data dictionary guides: https://www.citytechme.com/insights/pint-ae-data-dictionary-uae/ · https://orchidatax.com/pint-ae-data-dictionary-uae/ · https://tallysolutions.com/mena/uae-vat/format-of-e-invoice-in-uae/
- Timeline and ASP deadline: https://www.taxually.com/blog/uae-e-invoicing-2027 · https://www.e-invoice.app/blog/uae-einvoicing-asp-deadline-extended-october-2026 · https://tradeshift.com/resources/compliance/uae-e-invoicing-asp-deadline-buyers-guide/ · https://www.zoho.com/en-mea/techbizz/e-invoicing-uae-deadlines-penalties-requirements.html
