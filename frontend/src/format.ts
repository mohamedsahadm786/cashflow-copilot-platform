/** Display helpers. Amounts arrive as decimal strings ("89950.00") and are never turned
 *  into floats for arithmetic: only for display, where 2 places are exact enough. */

const AED = new Intl.NumberFormat("en-AE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function money(amount: string, currency = "AED"): string {
  return `${currency} ${AED.format(Number(amount))}`;
}

export function date(iso: string): string {
  const [y, m, d] = iso.split("-");
  return `${d ?? ""}/${m ?? ""}/${y ?? ""}`;
}

/** "rule:reference+amount+payer" → "Rule: reference + amount + payer" */
export function method(m: string): string {
  if (m === "manual") return "Matched by hand";
  const [kind, rest = ""] = m.split(":");
  const label = kind === "rule" ? "Rule" : kind === "ai" ? "AI" : (kind ?? "");
  return `${label}: ${rest.replaceAll("_", " ").replaceAll("+", " + ")}`;
}

const STATUS_LABELS: Record<string, string> = {
  pending_review: "Waiting for review",
  awaiting_controller: "Waiting for a controller",
  approved: "Approved",
  applied: "Applied",
  auto_applied: "Applied automatically",
  rejected: "Rejected",
  superseded: "Replaced",
  needs_manual_action: "Handle in the ERP",
  review: "Review",
  unmatched: "Unmatched",
  open: "Open",
  partially_paid: "Partially paid",
  paid: "Paid",
  credited: "Credited",
  // P1-11: an invoice's settlement status with a credit note (credited is not paid).
  partially_credited: "Partly credited",
  partially_paid_and_credited: "Partly paid and credited",
  paid_and_credited: "Paid and credited",
  cancelled: "Cancelled",
  // 3.9: disputes, their credit notes and their replies.
  investigating: "Investigating",
  recommended: "Recommended",
  awaiting_evidence: "Waiting for evidence",
  resolved: "Resolved",
  closed_no_action: "Closed, no action",
  requested: "Requested",
  created_in_erp: "Created in the ERP",
  e_invoice_submitted: "E-invoice submitted",
  accepted: "Accepted",
  draft: "Draft",
  sending: "Sending",
  sent: "Sent",
  blocked: "Blocked",
  failed: "Failed",
  discarded: "Discarded",
  needs_review: "Needs review",
  classified: "Classified",
};

export function statusLabel(s: string): string {
  return STATUS_LABELS[s] ?? s;
}

/** The dispute agent's and a person's action words (3.6 / 3.7). */
const ACTION_LABELS: Record<string, string> = {
  reject_claim: "Reject the claim",
  full_credit: "Full credit",
  partial_credit: "Partial credit",
  request_evidence: "Ask for evidence",
  escalate: "Escalate to a person",
};

export function actionLabel(a: string): string {
  return ACTION_LABELS[a] ?? a;
}

/** "damaged_goods" → "Damaged goods" */
export function words(code: string): string {
  const s = code.replaceAll("_", " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** "2026-11-05T09:30:00+04:00" → "05/11/2026 09:30" (the reader's own time zone). */
export function dateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${String(d.getFullYear())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
