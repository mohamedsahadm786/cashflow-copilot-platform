import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, api, newIdempotencyKey, unwrap, type Schemas } from "../api/client";
import { date, method, money, statusLabel } from "../format";
import { can, useMe } from "./AppLayout";
import { ReassignForm } from "./ReassignForm";

const DECIDABLE = new Set(["pending_review", "awaiting_controller"]);

function outcomeMessage(d: Schemas["DecisionOut"]): string {
  switch (d.outcome) {
    case "approved":
      return d.applied
        ? `Approved and applied: ${money(d.applied.total)}` +
            (d.applied.unapplied_left !== "0.00"
              ? ` (${money(d.applied.unapplied_left)} left over, a task was created)`
              : "")
        : "Approved";
    case "awaiting_controller":
      // 3.7b: above the company's dual-approval amount, even a high enough limit is step 1.
      return d.dual_approval
        ? `Step 1 recorded. Above its dual-approval amount this company needs two people: a different ${d.needs_role ?? "controller"} must give the final approval.`
        : `Step 1 recorded. A ${d.needs_role ?? "controller"} must give the final approval.`;
    case "needs_manual_action":
      return "Above every approval limit: a task was created to handle it in the ERP.";
    case "rejected":
      return "Rejected. Pick the right invoices below.";
    default:
      return d.outcome;
  }
}

export function LineDetail({ lineId }: { lineId: string }) {
  const queryClient = useQueryClient();
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [reassigning, setReassigning] = useState(false);
  const me = useMe();

  const line = useQuery({
    queryKey: ["bank-line", lineId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/bank-lines/{line_id}", { params: { path: { line_id: lineId } } }),
      ),
  });

  const decide = useMutation({
    mutationFn: async ({
      action,
      proposalId,
    }: {
      action: "approve" | "reject";
      proposalId: string;
    }) => {
      const path =
        action === "approve"
          ? ("/api/v1/proposals/{proposal_id}/approve" as const)
          : ("/api/v1/proposals/{proposal_id}/reject" as const);
      return unwrap(
        await api.POST(path, {
          params: {
            path: { proposal_id: proposalId },
            header: { "Idempotency-Key": newIdempotencyKey() },
          },
          body: {},
        }),
      );
    },
    onSuccess: (d) => {
      setMessage({ ok: true, text: outcomeMessage(d) });
      if (d.outcome === "rejected") setReassigning(true);
      void queryClient.invalidateQueries({ queryKey: ["bank-lines"] });
      void queryClient.invalidateQueries({ queryKey: ["bank-line", lineId] });
      void queryClient.invalidateQueries({ queryKey: ["invoices"] });
    },
    onError: (e) => {
      setMessage({
        ok: false,
        text: e instanceof ApiError ? `${e.problem.title}. ${e.problem.detail ?? ""}` : e.message,
      });
    },
  });

  if (line.isPending) return <p className="text-sm text-slate-500">Loading…</p>;
  if (line.error)
    return (
      <p role="alert" className="text-sm text-red-700">
        {line.error.message}
      </p>
    );
  const l = line.data;
  const p = l.proposal;
  const canDecide = p !== null && DECIDABLE.has(p.status);
  // 3.7b follow-up. The server decides; these only spare the person a click into a 4xx.
  const waitingForSomeoneElse = l.approved_step1_by_me; // I gave step 1: a different person
  const blocked = l.approve_blocked_reason ?? null; // the server would refuse my click (403)
  // Above every role's limit: "approving" only hands it to the ERP as a manual task (1.4b).
  const handOver = l.above_every_limit;
  const handOverNotice = l.highest_approval_limit
    ? `Above every approval limit in this company (highest: ${money(l.highest_approval_limit)}). It has to be handled in the ERP under your delegation of authority.`
    : "No role in this company has an approval limit for this. It has to be handled in the ERP under your delegation of authority.";
  // P1-07: matching by hand needs the same permission as uploading.
  const canReassign =
    (l.status === "review" || l.status === "unmatched") && can(me.data, "upload_and_match");

  return (
    <article className="space-y-4 rounded-xl bg-white p-5 ring-1 ring-slate-200">
      <header>
        <div className="flex items-baseline justify-between">
          <h2 className="text-lg font-semibold text-slate-900">{money(l.amount, l.currency)}</h2>
          <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700">
            {statusLabel(l.status)}
          </span>
        </div>
        <p className="text-sm text-slate-600">{l.reference_text ?? "(no reference)"}</p>
        <p className="text-xs text-slate-500">
          {date(l.value_date)} · {l.file_name} line {l.line_no}
          {l.unapplied_amount !== l.amount &&
            l.unapplied_amount !== "0.00" &&
            ` · ${money(l.unapplied_amount)} left over`}
        </p>
      </header>

      {p ? (
        <section aria-label="Suggestion" className="rounded-lg bg-slate-50 p-4">
          <p className="text-sm font-medium text-slate-900">
            {method(p.method)} · confidence {p.confidence} · {statusLabel(p.status)}
          </p>
          <p className="mt-1 text-sm text-slate-600">{p.reason}</p>
          <table className="mt-3 w-full text-sm">
            <thead className="text-left text-xs text-slate-500">
              <tr>
                <th className="py-1">Invoice</th>
                <th>Customer</th>
                <th className="text-right">Apply</th>
                <th className="text-right">Open now</th>
              </tr>
            </thead>
            <tbody>
              {p.allocations.map((a) => (
                <tr key={a.invoice_id} className="border-t border-slate-200">
                  <td className="py-1 font-mono">{a.invoice_number}</td>
                  <td>{a.customer_name}</td>
                  <td className="text-right">{money(a.amount)}</td>
                  <td className="text-right text-slate-500">{money(a.invoice_open_amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {canDecide && waitingForSomeoneElse && (
            <p role="note" className="mt-4 text-sm text-slate-500">
              You gave the first approval. Waiting for a different person.
            </p>
          )}
          {canDecide && !waitingForSomeoneElse && (
            <div className="mt-4 space-y-2">
              <div className="flex gap-2">
                <button
                  disabled={decide.isPending || blocked !== null}
                  title={blocked ?? undefined}
                  onClick={() => {
                    decide.mutate({ action: "approve", proposalId: p.proposal_id });
                  }}
                  className="rounded bg-emerald-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
                >
                  {decide.isPending && decide.variables.action === "approve"
                    ? handOver
                      ? "Handing over…"
                      : "Approving…"
                    : handOver
                      ? "Hand over to the ERP"
                      : `Approve ${money(p.total)}`}
                </button>
                <button
                  disabled={decide.isPending}
                  onClick={() => {
                    decide.mutate({ action: "reject", proposalId: p.proposal_id });
                  }}
                  className="rounded border border-slate-300 px-4 py-2 text-sm disabled:opacity-50"
                >
                  Reject
                </button>
              </div>
              {blocked && (
                <p role="note" className="text-xs text-slate-500">
                  {blocked}
                </p>
              )}
              {handOver && (
                <p role="note" className="text-xs text-amber-800">
                  {handOverNotice}
                </p>
              )}
            </div>
          )}
        </section>
      ) : (
        <p className="text-sm text-slate-600">No suggestion: nothing matched by rule.</p>
      )}

      {l.tasks
        .filter((t) => t.status === "open")
        .map((t) => (
          <section key={t.id} aria-label="Task" className="rounded-lg bg-amber-50 p-4 text-sm">
            <p className="font-medium text-amber-900">{t.title}</p>
            {t.ai_reason && (
              <p role="note" className="font-medium text-red-700">
                ⚠ {t.ai_reason}
              </p>
            )}
            {t.reason && <p className="text-amber-800">{t.reason}</p>}
            {t.candidates.length > 0 && (
              <p className="mt-1 text-amber-800">
                Candidates: {t.candidates.map((c) => `${c.number} (${money(c.open)})`).join(", ")}
              </p>
            )}
          </section>
        ))}

      {message && (
        <p
          role="status"
          className={`rounded px-3 py-2 text-sm ${message.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-700"}`}
        >
          {message.text}
        </p>
      )}

      {canReassign &&
        (reassigning ? (
          <ReassignForm
            line={l}
            onDone={(text) => {
              setReassigning(false);
              setMessage({ ok: true, text });
            }}
            onCancel={() => {
              setReassigning(false);
            }}
          />
        ) : (
          <button
            onClick={() => {
              setReassigning(true);
            }}
            className="text-sm text-slate-700 underline"
          >
            Match by hand (reassign)…
          </button>
        ))}
    </article>
  );
}
