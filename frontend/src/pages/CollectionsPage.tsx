import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, api, unwrap, type Schemas } from "../api/client";
import { date, dateTime, money, statusLabel } from "../format";
import { ReplyPanel } from "./ReplyPanel";

type CaseRow = Schemas["CollectionCaseOut"];
type CaseDetail = Schemas["CollectionCaseDetail"];

const STEP_LABELS: Record<string, string> = {
  pre_due: "Pre-due reminder",
  friendly: "1 · Friendly",
  firm: "2 · Firm",
  final_notice: "3 · Final notice",
  call: "Call the customer",
};
const PAUSE_LABELS: Record<string, string> = {
  dispute: "a dispute on the invoice",
  sales_hold: "a sales hold (open CRM deal)",
  promise_to_pay: "a promise to pay",
  no_allowlisted_contact: "no allowlisted AR contact",
  einvoice_rejected: "e-invoice rejected (fix and resend)",
};
const CASE_STATUS: Record<string, string> = {
  active: "Active",
  paused: "Paused",
  waiting_approval: "Waiting for approval",
  closed: "Closed",
  stopped: "Stopped",
};

export function caseStatus(c: CaseRow): string {
  const base = CASE_STATUS[c.status] ?? c.status;
  if (c.status === "paused" && c.paused_reason) {
    const until = c.next_action_on ? ` until ${date(c.next_action_on)}` : "";
    return `${base}: ${PAUSE_LABELS[c.paused_reason] ?? c.paused_reason}${until}`;
  }
  if ((c.status === "closed" || c.status === "stopped") && c.outcome) {
    return `${base} (${c.outcome.replaceAll("_", " ")})`;
  }
  return base;
}

function problemText(e: Error): string {
  return e instanceof ApiError ? `${e.problem.title}. ${e.problem.detail ?? ""}` : e.message;
}

/** 4.1: every collection case (one per overdue invoice), the ones waiting for a person first. */
export function CollectionsPage({ onOpen }: { onOpen: (caseId: string) => void }) {
  const list = useQuery({
    queryKey: ["collections"],
    queryFn: async () => unwrap(await api.GET("/api/v1/collections", {})),
  });
  const rows = list.data?.items ?? [];
  return (
    <section aria-label="Collections" className="space-y-3">
      <h1 className="text-lg font-semibold text-slate-900">Collections</h1>
      <p className="text-sm text-slate-600">
        One case per overdue invoice. Reminders at +1, +15 and +30 days after the due date (each
        approved by a person; the final notice by a controller), then a call at +45 days.
      </p>
      {list.isError && (
        <p role="alert" className="text-red-700">
          {problemText(list.error)}
        </p>
      )}
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-slate-500">
          <tr>
            <th className="py-1">Customer</th>
            <th>Invoice</th>
            <th className="text-right">Open amount</th>
            <th className="text-right">Days overdue</th>
            <th>Last step</th>
            <th>Status</th>
            <th>Next action</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c) => (
            <tr
              key={c.id}
              className="cursor-pointer border-t border-slate-200 hover:bg-white"
              onClick={() => {
                onOpen(c.id);
              }}
            >
              <td className="py-1.5">{c.customer_name}</td>
              <td className="font-mono">{c.invoice_number}</td>
              <td className="text-right">{money(c.open_amount, c.currency)}</td>
              <td className="text-right" data-testid="days-overdue">
                {overdueAsOf(c)}
              </td>
              <td>{c.step_name ? (STEP_LABELS[c.step_name] ?? c.step_name) : "—"}</td>
              <td data-testid="case-status">{caseStatus(c)}</td>
              <td>{c.next_action_on ? date(c.next_action_on) : "—"}</td>
            </tr>
          ))}
          {rows.length === 0 && !list.isLoading && (
            <tr>
              <td colSpan={7} className="py-3 text-slate-500">
                No collection cases yet: the daily scan opens one per overdue invoice.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </section>
  );
}

const STEP_BY_NUMBER = ["pre-due", "friendly", "firm", "final notice", "call"];

/** Days overdue with the case's own "as of" (Demo 4 finding 6): `make collections-scan
 *  TODAY=…` evaluates a case as of another day than the real today. */
export function overdueAsOf(c: CaseRow): string {
  return `${String(c.days_overdue_as_of)} (as of ${date(c.as_of)})`;
}

/**
 * One timeline line. Demo 4 finding 5: an approval row's `step` is the **approval** step
 * (maker-checker), not the reminder's: "message approved by Sara Khan (final approval)" or
 * "(step 1 of 2)"; a case row's `step` is the reminder: "reminder step 3: final notice".
 */
export function timelineText(
  action: string,
  details: Record<string, unknown>,
  actorName: string | null = null,
): string {
  const comment =
    typeof details.comment === "string" && details.comment ? ` “${details.comment}”` : "";
  const decision = /^outbound_message\.(approved|rejected)(?:_step(\d))?$/.exec(action);
  if (decision && typeof details.is_final === "boolean") {
    const verb = decision[1] ?? "decided";
    const step = typeof details.step === "number" ? details.step : 1;
    const by = actorName ? ` by ${actorName}` : "";
    let stage = "";
    if (verb === "approved") {
      stage = details.is_final
        ? step > 1
          ? ` (final approval, step ${String(step)} of ${String(step)})`
          : " (final approval)"
        : ` (step ${String(step)} of ${String(step + 1)})`;
    }
    return `message ${verb}${by}${stage}${comment}`;
  }
  const what = action.replace("collection_case.", "").replace("outbound_message.", "message ");
  const bits: string[] = [];
  for (const key of ["reason", "step", "source", "fallback_reason", "outcome", "why", "until"]) {
    const v = details[key];
    if (key === "step" && typeof v === "number") {
      const name = STEP_BY_NUMBER[v];
      bits.push(`reminder step ${String(v)}${name ? `: ${name}` : ""}`);
    } else if (typeof v === "string" || typeof v === "number") {
      if (v !== "") bits.push(`${key.replace("_", " ")}: ${String(v)}`);
    }
  }
  const who = actorName ? ` · ${actorName}` : "";
  return `${what.replaceAll("_", " ")}${bits.length ? ` (${bits.join(", ")})` : ""}${comment}${who}`;
}

/** One case: its facts, the reminder drafts with their decision panel, a person's stop and
 *  skip, and the timeline of every audited step (drafts, approvals, pauses, sends). */
export function CollectionDetail({ caseId }: { caseId: string }) {
  const queryClient = useQueryClient();
  const key = ["collection", caseId] as const;
  const detail = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/collections/{case_id}", { params: { path: { case_id: caseId } } }),
      ),
  });
  const [comment, setComment] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const act = useMutation({
    mutationFn: async (what: "stop" | "skip") => {
      const path =
        what === "stop"
          ? ("/api/v1/collections/{case_id}/stop" as const)
          : ("/api/v1/collections/{case_id}/skip" as const);
      return unwrap(
        await api.POST(path, {
          params: { path: { case_id: caseId } },
          body: what === "stop" ? { comment } : { comment: comment || null },
        }),
      );
    },
    onSuccess: (_, what) => {
      setNote({
        ok: true,
        text:
          what === "stop"
            ? "Stopped: no more reminders for this invoice."
            : "Step skipped: the case goes on to the next step on its date.",
      });
      setComment("");
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({ queryKey: ["collections"] });
    },
    onError: (e) => {
      setNote({ ok: false, text: problemText(e) });
    },
  });

  if (detail.isLoading) return <p className="text-sm text-slate-500">Loading…</p>;
  if (detail.isError) {
    return (
      <p role="alert" className="text-red-700">
        {problemText(detail.error)}
      </p>
    );
  }
  const c: CaseDetail | undefined = detail.data;
  if (!c) return null;
  const ended = c.status === "closed" || c.status === "stopped";
  const live = c.drafts.filter((d) => d.status === "pending" || d.status === "approved");

  return (
    <section aria-label="Collection case" className="space-y-4">
      <div className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-lg font-semibold text-slate-900">
          {c.customer_name} · <span className="font-mono">{c.invoice_number}</span>
        </h1>
        <span data-testid="case-status" className="rounded bg-slate-200 px-2 py-0.5 text-xs">
          {caseStatus(c)}
        </span>
      </div>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
        <dt className="text-slate-500">Open amount</dt>
        <dd>{money(c.open_amount, c.currency)}</dd>
        <dt className="text-slate-500">Invoice total</dt>
        <dd>{money(c.invoice_total, c.currency)}</dd>
        <dt className="text-slate-500">Due date</dt>
        <dd>{date(c.due_date)}</dd>
        <dt className="text-slate-500">Days overdue</dt>
        <dd data-testid="days-overdue" title={`${String(c.days_overdue)} as of today`}>
          {overdueAsOf(c)}
        </dd>
        <dt className="text-slate-500">Last step</dt>
        <dd>{c.step_name ? (STEP_LABELS[c.step_name] ?? c.step_name) : "—"}</dd>
        <dt className="text-slate-500">Next action</dt>
        <dd>{c.next_action_on ? date(c.next_action_on) : "—"}</dd>
      </dl>

      {c.tasks.length > 0 && (
        <div className="space-y-1">
          {c.tasks.map((t) => (
            <p
              key={t.id}
              role="note"
              className="rounded bg-amber-50 px-3 py-2 text-sm text-amber-900"
            >
              Needs a person ({t.assignee_role ? statusLabel(t.assignee_role) : "anyone"}):{" "}
              {t.title}
            </p>
          ))}
        </div>
      )}

      {live.map((d) => (
        <div key={d.id} className="space-y-1">
          <p className="text-xs text-slate-600">
            {STEP_LABELS[d.step_name] ?? d.step_name} · tone {d.tone} ·{" "}
            {d.source === "model" ? `drafted by ${d.model ?? "the model"}` : "reviewed template"}
            {d.fallback_reason ? ` (the model's draft was not used: ${d.fallback_reason})` : ""}
            {d.message.required_role === "controller" ? " · needs a controller's approval" : ""}
          </p>
          <ReplyPanel
            message={d.message}
            mayDecide={c.may_decide}
            refreshKey={key}
            noun="reminder"
          />
        </div>
      ))}

      {!ended && c.may_decide && (
        <div className="space-y-2 rounded-lg bg-slate-50 p-4 text-sm">
          <label className="block text-xs text-slate-600">
            Comment (required to stop)
            <input
              aria-label="Comment"
              className="mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-sm"
              maxLength={500}
              value={comment}
              onChange={(e) => {
                setComment(e.target.value);
              }}
            />
          </label>
          <div className="flex gap-2">
            <button
              disabled={act.isPending}
              onClick={() => {
                act.mutate("skip");
              }}
              className="rounded border border-slate-300 px-3 py-1.5 disabled:opacity-50"
            >
              Skip this step
            </button>
            <button
              disabled={act.isPending || comment.trim() === ""}
              title={comment.trim() === "" ? "Say why the reminders stop" : undefined}
              onClick={() => {
                act.mutate("stop");
              }}
              className="rounded bg-red-700 px-3 py-1.5 text-white disabled:opacity-50"
            >
              Stop reminders
            </button>
          </div>
        </div>
      )}
      {note && (
        <p
          role="status"
          className={`rounded px-3 py-2 text-sm ${note.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-700"}`}
        >
          {note.text}
        </p>
      )}

      <div>
        <h2 className="text-sm font-semibold text-slate-900">Timeline</h2>
        <ol className="mt-1 space-y-1 text-sm">
          {c.timeline.map((t, i) => (
            <li key={i} className="flex gap-3">
              <span className="w-36 shrink-0 text-slate-500">{dateTime(t.at)}</span>
              <span data-testid="timeline-text">
                {timelineText(t.action, t.details, t.actor_name ?? null)}
              </span>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}
