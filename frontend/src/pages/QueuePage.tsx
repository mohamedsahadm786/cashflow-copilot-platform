import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useState } from "react";

import { api, unwrap, type Schemas } from "../api/client";
import { date, method, money, statusLabel } from "../format";
import { LineDetail } from "./LineDetail";

type LineStatus = Schemas["BankLineStatus"];
const TABS: { status: LineStatus; label: string }[] = [
  { status: "review", label: "Waiting for review" },
  { status: "unmatched", label: "Unmatched" },
  { status: "auto_applied", label: "Applied automatically" },
  { status: "applied", label: "Applied" },
];

export function useLines(status: LineStatus) {
  return useQuery({
    queryKey: ["bank-lines", status],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/bank-lines", { params: { query: { status, limit: 200 } } })),
  });
}

/** The cash review queue: payments on the left, the chosen one on the right. */
export function QueuePage() {
  const [status, setStatus] = useState<LineStatus>("review");
  const lines = useLines(status);
  const { lineId } = useParams({ strict: false });

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <section aria-label="Payments">
        <div className="mb-3 flex flex-wrap gap-2" role="tablist">
          {TABS.map((t) => (
            <button
              key={t.status}
              role="tab"
              aria-selected={status === t.status}
              onClick={() => {
                setStatus(t.status);
              }}
              className={`rounded-full px-3 py-1 text-sm ${
                status === t.status
                  ? "bg-slate-900 text-white"
                  : "bg-white text-slate-700 ring-1 ring-slate-200"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
        {lines.isPending && <p className="text-sm text-slate-500">Loading…</p>}
        {lines.error && (
          <p role="alert" className="text-sm text-red-700">
            {lines.error.message}
          </p>
        )}
        {lines.data && lines.data.items.length === 0 && (
          <p className="rounded bg-white p-6 text-center text-sm text-slate-500 ring-1 ring-slate-200">
            Nothing here.
          </p>
        )}
        <ul className="space-y-2">
          {lines.data?.items.map((line) => (
            <li key={line.id}>
              <Link
                to="/queue/$lineId"
                params={{ lineId: line.id }}
                className={`block rounded-lg bg-white p-3 ring-1 hover:ring-slate-400 ${
                  lineId === line.id ? "ring-2 ring-slate-900" : "ring-slate-200"
                }`}
              >
                <div className="flex items-baseline justify-between gap-3">
                  <span className="font-medium text-slate-900">
                    {money(line.amount, line.currency)}
                  </span>
                  <span className="text-xs text-slate-500">{date(line.value_date)}</span>
                </div>
                <p className="truncate text-sm text-slate-600">
                  {line.reference_text ?? "(no reference)"}
                </p>
                {line.proposal && (
                  <p className="mt-1 text-xs text-slate-500">
                    {method(line.proposal.method)} · {line.proposal.confidence} ·{" "}
                    {line.proposal.allocations.map((a) => a.invoice_number).join(", ")} ·{" "}
                    {statusLabel(line.proposal.status)}
                  </p>
                )}
              </Link>
            </li>
          ))}
        </ul>
      </section>
      <section aria-label="Selected payment">
        {lineId ? (
          <LineDetail key={lineId} lineId={lineId} />
        ) : (
          <p className="rounded bg-white p-6 text-sm text-slate-500 ring-1 ring-slate-200">
            Pick a payment to see its suggestion.
          </p>
        )}
      </section>
    </div>
  );
}
