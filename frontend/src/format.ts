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
  cancelled: "Cancelled",
};

export function statusLabel(s: string): string {
  return STATUS_LABELS[s] ?? s;
}
