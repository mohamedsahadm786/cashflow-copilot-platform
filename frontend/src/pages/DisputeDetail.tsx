import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, api, newIdempotencyKey, unwrap, type Schemas } from "../api/client";
import { actionLabel, date, dateTime, money, statusLabel, words } from "../format";
import { EvidenceCard, evidenceDomId } from "./EvidenceCard";
import { OriginalEmail } from "./OriginalEmail";
import { ReplyPanel } from "./ReplyPanel";

type Detail = Schemas["DisputeDetail"];
type Decided = Schemas["DisputeDecisionOut"];
type DecidedAction = Schemas["DecidedAction"];

const DECIDABLE = new Set(["recommended", "awaiting_controller"]);
const CREDITS = new Set(["full_credit", "partial_credit"]);
export const MODIFY_ACTIONS: DecidedAction[] = [
  "reject_claim",
  "full_credit",
  "partial_credit",
  "request_evidence",
];

/** "1,170.00" → 117000 (cents), or null for anything that is not a positive 2-decimal
 *  amount. Integers, so comparing amounts never meets float rounding. */
export function cents(text: string): number | null {
  const t = text.replaceAll(",", "").trim();
  if (!/^\d{1,16}(\.\d{1,2})?$/.test(t)) return null;
  const [whole = "0", frac = ""] = t.split(".");
  const value = Number(whole) * 100 + Number(frac.padEnd(2, "0"));
  return value > 0 ? value : null;
}

function aed(c: number): string {
  return money((c / 100).toFixed(2));
}

/**
 * The checks the server runs on a person's decision (`check_decision`, 3.7), as hints before
 * the click: a credit needs the linked invoice and an amount, at most the claimed amount
 * (a full credit is exactly it) and at most what the invoice still owes today. The server
 * checks again; these only spare a round trip.
 */
export function modifyErrors(
  action: DecidedAction,
  amountText: string,
  claimed: string | null,
  openAmount: string | null,
): string[] {
  if (!CREDITS.has(action)) return [];
  const errors: string[] = [];
  if (openAmount === null) errors.push("A credit needs the dispute's invoice.");
  if (amountText.trim() === "") return [...errors, `${actionLabel(action)} needs an amount.`];
  const amount = cents(amountText);
  if (amount === null) return [...errors, "Use a positive amount with at most 2 decimals."];
  const claim = claimed === null ? null : cents(claimed);
  if (claim !== null) {
    if (amount > claim) errors.push(`${aed(amount)} is more than the claimed ${aed(claim)}.`);
    else if (action === "full_credit" && amount !== claim)
      errors.push(`A full credit is the claimed amount, ${aed(claim)}.`);
  }
  const open = openAmount === null ? null : cents(openAmount);
  if (open !== null && amount > open)
    errors.push(`${aed(amount)} is more than the invoice still owes (${aed(open)}).`);
  return errors;
}

function outcomeMessage(d: Decided): string {
  switch (d.outcome) {
    case "approved":
      if (d.dispute_status === "approved")
        return `Approved: a credit note of ${money(d.decided_amount ?? "0")} will be created in the ERP; the reply to the customer is drafted after it.`;
      if (d.dispute_status === "awaiting_evidence")
        return "Approved: the customer is asked for evidence. Nothing is credited meanwhile.";
      return "Approved: the claim is rejected. Nothing is credited.";
    case "awaiting_controller":
      return d.dual_approval
        ? `Step 1 recorded. Above its dual-approval amount this company needs two people: a different ${d.needs_role ?? "controller"} must give the final approval.`
        : `Step 1 recorded. A ${d.needs_role ?? "controller"} must give the final approval.`;
    case "needs_manual_action":
      return "Above every approval limit: a task was created to handle it in the ERP.";
    case "rejected":
      return "Rejected: the dispute is closed with no action.";
    default:
      return d.outcome;
  }
}

function problemText(e: Error): string {
  return e instanceof ApiError ? `${e.problem.title}. ${e.problem.detail ?? ""}` : e.message;
}

function Facts({ d }: { d: Detail }) {
  const f = d.facts;
  return (
    <section aria-label="Checked facts" className="rounded-lg bg-slate-50 p-4 text-sm">
      <p className="font-medium text-slate-900">Checked facts from the customer&apos;s email</p>
      <p className="text-xs text-slate-500">
        What the quarantined extractor read and the grounding check confirmed (the agent view). The
        agent never saw the email&apos;s own text.
      </p>
      {!f ? (
        <p className="mt-2 text-slate-600">No source email (a dispute recorded by hand).</p>
      ) : (
        <>
          <dl className="mt-2 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-0.5">
            <dt className="text-slate-500">From</dt>
            <dd className="font-mono">{f.from_email ?? "(unknown)"}</dd>
            <dt className="text-slate-500">Received</dt>
            <dd>{dateTime(f.received_at)}</dd>
            {f.valid ? (
              <>
                <dt className="text-slate-500">Claim</dt>
                <dd>{words(f.claim_type ?? "other")}</dd>
                <dt className="text-slate-500">Asks for</dt>
                <dd>{words(f.asks_for ?? "none")}</dd>
                <dt className="text-slate-500">Invoices named</dt>
                <dd className="font-mono">{f.invoice_refs.join(", ") || "—"}</dd>
                <dt className="text-slate-500">Amounts named</dt>
                <dd>{f.amounts.map((a) => money(a)).join(", ") || "—"}</dd>
                <dt className="text-slate-500">Quantity</dt>
                <dd>{f.quantity ?? "—"}</dd>
                <dt className="text-slate-500">Language</dt>
                <dd>{f.language ?? "—"}</dd>
              </>
            ) : (
              <>
                <dt className="text-slate-500">Facts</dt>
                <dd className="text-amber-800">
                  Did not pass the grounding check: none were given to the agent.
                </dd>
              </>
            )}
            <dt className="text-slate-500">Attachments</dt>
            <dd>
              {f.attachments.images ?? 0} image(s), {f.attachments.pdf_documents ?? 0} PDF(s),{" "}
              {f.attachments.other ?? 0} other (never opened)
            </dd>
          </dl>
          <div className="mt-3">
            <OriginalEmail emailId={f.email_id} />
          </div>
        </>
      )}
    </section>
  );
}

function Recommendation({
  d,
  highlighted,
  onCite,
}: {
  d: Detail;
  highlighted: string | null;
  onCite: (handle: string) => void;
}) {
  const r = d.recommendation;
  if (!r)
    return (
      <section aria-label="Recommendation" className="rounded-lg bg-slate-50 p-4 text-sm">
        <p className="text-slate-600">The agent has not recommended anything yet.</p>
      </section>
    );
  return (
    <section aria-label="Recommendation" className="space-y-2 rounded-lg bg-slate-50 p-4 text-sm">
      <p className="font-medium text-slate-900">
        Recommendation: {actionLabel(r.action)}
        {r.amount ? ` ${money(r.amount)}` : ""}
      </p>
      <p dir="auto" className="text-slate-700">
        {r.rationale}
      </p>
      {r.claims.length > 0 && (
        <ul aria-label="Claims" className="space-y-1">
          {r.claims.map((c, i) => (
            <li key={i} className="flex items-start gap-2">
              <button
                aria-label={`Show evidence ${c.evidence_id}`}
                aria-pressed={highlighted === c.evidence_id}
                onClick={() => {
                  onCite(c.evidence_id);
                }}
                className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-xs text-white hover:bg-slate-600"
              >
                {c.evidence_id}
              </button>
              <span dir="auto" className="text-slate-800">
                {c.text}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2 text-xs">
        {r.escalation_required && (
          <span className="rounded bg-amber-100 px-2 py-0.5 text-amber-900">
            Needs a {r.needs_role ?? "higher"} approval
          </span>
        )}
        {r.above_every_limit && (
          <span className="rounded bg-red-100 px-2 py-0.5 text-red-800">
            Above every approval limit
          </span>
        )}
        {r.action === "escalate" && (
          <span className="rounded bg-amber-100 px-2 py-0.5 text-amber-900">
            The agent asks a person to decide
          </span>
        )}
        <span className="rounded bg-slate-200 px-2 py-0.5 text-slate-700">
          {r.stop_reason || "answered"} · {r.tool_calls} tool call(s)
          {r.model ? ` · ${r.model}` : ""}
        </span>
      </div>
      {r.validation_errors.length > 0 && (
        <div role="note" className="rounded bg-amber-50 p-2 text-xs text-amber-900">
          The code&apos;s checks overruled the model&apos;s answer:
          <ul className="list-disc pl-5">
            {r.validation_errors.map((v) => (
              <li key={v}>{v}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

/** Approve / Modify / Reject on a dispute, with the button states of the 3.7b queue. */
function Decision({ d }: { d: Detail }) {
  const queryClient = useQueryClient();
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [modifying, setModifying] = useState(false);
  const [action, setAction] = useState<DecidedAction>("partial_credit");
  const [amount, setAmount] = useState("");
  const [comment, setComment] = useState("");

  const decide = useMutation({
    mutationFn: async (
      v: { kind: "approve" } | { kind: "modify" } | { kind: "reject" },
    ): Promise<Decided> => {
      const key = { "Idempotency-Key": newIdempotencyKey() };
      const note = comment.trim() ? { comment: comment.trim() } : {};
      if (v.kind === "reject")
        return unwrap(
          await api.POST("/api/v1/disputes/{dispute_id}/reject", {
            params: { path: { dispute_id: d.id }, header: key },
            body: note,
          }),
        );
      const modify =
        v.kind === "modify"
          ? {
              modify: {
                action,
                ...(CREDITS.has(action) ? { amount: amount.replaceAll(",", "").trim() } : {}),
              },
            }
          : {};
      return unwrap(
        await api.POST("/api/v1/disputes/{dispute_id}/approve", {
          params: { path: { dispute_id: d.id }, header: key },
          body: { ...note, ...modify },
        }),
      );
    },
    onSuccess: (out) => {
      setMessage({ ok: true, text: outcomeMessage(out) });
      setModifying(false);
      void queryClient.invalidateQueries({ queryKey: ["dispute", d.id] });
      void queryClient.invalidateQueries({ queryKey: ["disputes"] });
    },
    onError: (e) => {
      setMessage({ ok: false, text: problemText(e) });
    },
  });

  if (!DECIDABLE.has(d.status) || !d.may_decide)
    return message ? (
      <p role="status" className="rounded bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
        {message.text}
      </p>
    ) : null;

  const finalStep = d.status === "awaiting_controller";
  const asIsAction = finalStep ? d.decided_action : (d.recommendation?.action ?? null);
  const asIsAmount = finalStep ? d.decided_amount : d.recommended_amount;
  // 3.7b follow-up. The server decides; these only spare the person a click into a 4xx.
  const waitingForSomeoneElse = d.approved_step1_by_me;
  const blocked = d.approve_blocked_reason ?? null;
  const handOver = d.above_every_limit;
  // The agent escalated: it is asking a person to choose, so "approve as is" doesn't exist.
  const escalated = asIsAction === "escalate";
  const handOverNotice = d.highest_approval_limit
    ? `Above every approval limit in this company (highest: ${money(d.highest_approval_limit)}). It has to be handled in the ERP under your delegation of authority.`
    : "No role in this company has an approval limit for this. It has to be handled in the ERP under your delegation of authority.";
  const errors = modifyErrors(action, amount, d.claimed_amount, d.invoice_open_amount ?? null);
  const busy = decide.isPending;

  return (
    <section
      aria-label="Decision"
      className="space-y-3 rounded-lg bg-white p-4 text-sm ring-1 ring-slate-200"
    >
      <p className="font-medium text-slate-900">
        {finalStep ? "Final approval" : "Your decision"}
        {finalStep && asIsAction
          ? `: step 1 approved ${actionLabel(asIsAction)}${asIsAmount ? ` ${money(asIsAmount)}` : ""}`
          : ""}
      </p>
      {waitingForSomeoneElse ? (
        <p role="note" className="text-sm text-slate-500">
          You gave the first approval. Waiting for a different person.
        </p>
      ) : (
        <>
          <label className="block text-xs text-slate-600">
            Comment (optional)
            <input
              aria-label="Comment"
              dir="auto"
              maxLength={2000}
              className="mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-sm"
              value={comment}
              onChange={(e) => {
                setComment(e.target.value);
              }}
            />
          </label>
          <div className="flex flex-wrap gap-2">
            {!escalated && asIsAction && (
              <button
                disabled={busy || blocked !== null}
                title={blocked ?? undefined}
                onClick={() => {
                  decide.mutate({ kind: "approve" });
                }}
                className="rounded bg-emerald-700 px-4 py-2 font-medium text-white disabled:opacity-50"
              >
                {decide.isPending && decide.variables.kind === "approve"
                  ? handOver
                    ? "Handing over…"
                    : "Approving…"
                  : handOver
                    ? "Hand over to the ERP"
                    : `Approve: ${actionLabel(asIsAction)}${asIsAmount ? ` ${money(asIsAmount)}` : ""}`}
              </button>
            )}
            <button
              disabled={busy}
              aria-expanded={modifying}
              onClick={() => {
                setModifying(!modifying);
              }}
              className="rounded border border-slate-300 px-4 py-2 disabled:opacity-50"
            >
              Modify…
            </button>
            <button
              disabled={busy}
              onClick={() => {
                decide.mutate({ kind: "reject" });
              }}
              className="rounded border border-slate-300 px-4 py-2 disabled:opacity-50"
            >
              {decide.isPending && decide.variables.kind === "reject" ? "Rejecting…" : "Reject"}
            </button>
          </div>
          {escalated && (
            <p role="note" className="text-xs text-amber-800">
              The agent escalated this dispute: choose the action yourself with Modify.
            </p>
          )}
          {blocked && !escalated && (
            <p role="note" className="text-xs text-slate-500">
              {blocked}
            </p>
          )}
          {handOver && !escalated && (
            <p role="note" className="text-xs text-amber-800">
              {handOverNotice}
            </p>
          )}
          {modifying && (
            <form
              aria-label="Modify"
              className="space-y-2 rounded bg-slate-50 p-3"
              onSubmit={(e) => {
                e.preventDefault();
                if (errors.length === 0) decide.mutate({ kind: "modify" });
              }}
            >
              <div className="flex flex-wrap gap-3">
                <label className="flex flex-col text-xs text-slate-600">
                  Action
                  <select
                    aria-label="Modified action"
                    className="rounded border border-slate-300 bg-white px-2 py-1 text-sm"
                    value={action}
                    onChange={(e) => {
                      setAction(e.target.value as DecidedAction);
                    }}
                  >
                    {MODIFY_ACTIONS.map((a) => (
                      <option key={a} value={a}>
                        {actionLabel(a)}
                      </option>
                    ))}
                  </select>
                </label>
                {CREDITS.has(action) && (
                  <label className="flex flex-col text-xs text-slate-600">
                    Amount (AED)
                    <input
                      aria-label="Modified amount"
                      inputMode="decimal"
                      className="rounded border border-slate-300 px-2 py-1 text-sm"
                      value={amount}
                      onChange={(e) => {
                        setAmount(e.target.value);
                      }}
                    />
                  </label>
                )}
              </div>
              <p className="text-xs text-slate-500">
                {d.claimed_amount ? `Claimed ${money(d.claimed_amount)}` : "No amount claimed"}
                {d.invoice_open_amount
                  ? ` · the invoice still owes ${money(d.invoice_open_amount)}`
                  : " · no linked invoice"}
              </p>
              {errors.length > 0 && (
                <ul aria-label="Modify problems" className="list-disc pl-5 text-xs text-red-700">
                  {errors.map((x) => (
                    <li key={x}>{x}</li>
                  ))}
                </ul>
              )}
              <button
                type="submit"
                disabled={busy || errors.length > 0}
                className="rounded bg-slate-800 px-4 py-2 text-white disabled:opacity-50"
              >
                {decide.isPending && decide.variables.kind === "modify"
                  ? "Approving…"
                  : `Approve the modified decision`}
              </button>
            </form>
          )}
        </>
      )}
      {message && (
        <p
          role="status"
          className={`rounded px-3 py-2 ${message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-700"}`}
        >
          {message.text}
        </p>
      )}
    </section>
  );
}

function History({ d }: { d: Detail }) {
  if (d.approvals.length === 0 && !d.credit_note) return null;
  return (
    <section aria-label="History" className="rounded-lg bg-slate-50 p-4 text-sm">
      {d.approvals.length > 0 && (
        <ul className="space-y-1">
          {d.approvals.map((a) => (
            <li key={`${a.user_id}-${a.created_at}`} className="text-slate-700">
              {dateTime(a.created_at)} · {a.user_name ?? a.user_id} ({statusLabel(a.role)}){" "}
              {a.decision} step {a.step}
              {a.is_final ? " (final)" : ""}
              {a.amount ? ` · ${money(a.amount)}` : ""}
              {a.comment ? ` · “${a.comment}”` : ""}
            </li>
          ))}
        </ul>
      )}
      {d.credit_note && (
        <p className="mt-2 text-slate-800">
          Credit note {money(d.credit_note.amount)} · {statusLabel(d.credit_note.status)} · ERP ref{" "}
          {d.credit_note.erp_ref}
          {d.credit_note.number ? ` · ERP number ${d.credit_note.number}` : ""}
        </p>
      )}
    </section>
  );
}

/** One dispute: the checked facts, the recommendation and its evidence, the decision, the
 *  reply. Evidence citations scroll to and highlight their card. */
export function DisputeDetail({ disputeId }: { disputeId: string }) {
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const dispute = useQuery({
    queryKey: ["dispute", disputeId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/disputes/{dispute_id}", {
          params: { path: { dispute_id: disputeId } },
        }),
      ),
  });

  if (dispute.isPending) return <p className="text-sm text-slate-500">Loading…</p>;
  if (dispute.error)
    return (
      <p role="alert" className="text-sm text-red-700">
        {dispute.error.message}
      </p>
    );
  const d = dispute.data;
  const cite = (handle: string) => {
    setHighlighted(handle);
    document
      .getElementById(evidenceDomId(handle))
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  return (
    <article className="grid gap-6 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
      <div className="space-y-4">
        <header className="rounded-xl bg-white p-5 ring-1 ring-slate-200">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="text-lg font-semibold text-slate-900">
              {d.ref} · {d.customer_name}
            </h2>
            <span
              data-testid="dispute-status"
              className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700"
            >
              {statusLabel(d.status)}
            </span>
          </div>
          <p className="text-sm text-slate-600">
            {words(d.claim_type)} · invoice{" "}
            <span className="font-mono">{d.invoice_number ?? "not linked"}</span> · claimed{" "}
            {d.claimed_amount ? money(d.claimed_amount) : "no amount named"}
            {d.invoice_open_amount ? ` · invoice still owes ${money(d.invoice_open_amount)}` : ""}
          </p>
          <p className="text-xs text-slate-500">
            Opened {date(d.opened_on)}
            {d.delivered_on ? ` · delivered ${date(d.delivered_on)}` : " · delivery date unknown"}
            {d.resolved_on ? ` · resolved ${date(d.resolved_on)}` : ""}
          </p>
        </header>
        <Facts d={d} />
        <Recommendation d={d} highlighted={highlighted} onCite={cite} />
        <Decision d={d} />
        <History d={d} />
        {d.messages.map((m) => (
          <ReplyPanel key={m.id} message={m} disputeId={d.id} mayDecide={d.may_decide} />
        ))}
      </div>
      <aside aria-label="Evidence" className="space-y-3">
        <h3 className="text-sm font-semibold text-slate-900">
          Evidence the agent was shown ({d.evidence.length})
        </h3>
        {d.evidence.length === 0 && (
          <p className="text-sm text-slate-600">No evidence (the agent did not run).</p>
        )}
        {d.evidence.map((e) => (
          <EvidenceCard key={e.id} e={e} highlighted={highlighted === e.handle} />
        ))}
      </aside>
    </article>
  );
}
