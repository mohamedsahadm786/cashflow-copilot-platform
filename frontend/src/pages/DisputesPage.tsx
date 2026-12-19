import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap, type Schemas } from "../api/client";
import { actionLabel, date, money, statusLabel, words } from "../format";

type DisputeStatus = Schemas["DisputeStatus"];

/** The statuses a person filters by (3.9, approved 30 Nov 2026), in the order work flows. */
export const STATUS_FILTERS: DisputeStatus[] = [
  "investigating",
  "recommended",
  "awaiting_controller",
  "awaiting_evidence",
  "approved",
  "resolved",
  "closed_no_action",
  "needs_manual_action",
];
const PAGE = 50;

/** Every dispute of the company, newest first, filtered by status, 50 at a time. */
export function DisputesPage({ onOpen }: { onOpen: (disputeId: string) => void }) {
  const [status, setStatus] = useState<DisputeStatus | "">("");
  const pages = useInfiniteQuery({
    queryKey: ["disputes", status],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/disputes", {
          params: {
            query: {
              limit: PAGE,
              ...(status ? { status } : {}),
              ...(pageParam ? { after: pageParam } : {}),
            },
          },
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_after ?? undefined,
  });
  const rows = pages.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-label="Disputes" className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <h1 className="text-lg font-semibold text-slate-900">Disputes</h1>
        <label className="ml-auto flex flex-col text-xs text-slate-600">
          Status
          <select
            aria-label="Status"
            className="rounded border border-slate-300 bg-white px-2 py-1 text-sm"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as DisputeStatus | "");
            }}
          >
            <option value="">All</option>
            {STATUS_FILTERS.map((s) => (
              <option key={s} value={s}>
                {statusLabel(s)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {pages.isPending && <p className="text-sm text-slate-500">Loading…</p>}
      {pages.error && (
        <p role="alert" className="text-sm text-red-700">
          {pages.error.message}{" "}
          <button
            type="button"
            className="ml-2 rounded border border-red-300 px-2 py-0.5 text-xs text-red-800"
            onClick={() => void pages.refetch()}
          >
            Try again
          </button>
        </p>
      )}
      {pages.data && rows.length === 0 && (
        <p className="text-sm text-slate-600">No disputes with this status.</p>
      )}
      {rows.length > 0 && (
        <table className="w-full rounded-xl bg-white text-sm ring-1 ring-slate-200">
          <thead className="text-left text-xs text-slate-500">
            <tr>
              <th className="px-3 py-2">Status</th>
              <th>Ref</th>
              <th>Customer</th>
              <th>Invoice</th>
              <th className="text-right">Claimed</th>
              <th className="pl-4">Recommended</th>
              <th className="pr-3">Opened</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.id} className="border-t border-slate-100 hover:bg-slate-50">
                <td className="px-3 py-2">
                  <span className="rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700">
                    {statusLabel(d.status)}
                  </span>
                </td>
                <td>
                  <button
                    className="font-mono text-slate-900 underline"
                    onClick={() => {
                      onOpen(d.id);
                    }}
                  >
                    {d.ref}
                  </button>
                </td>
                <td>{d.customer_name}</td>
                <td className="font-mono">{d.invoice_number ?? "—"}</td>
                <td className="text-right">
                  {d.claimed_amount ? money(d.claimed_amount) : "not named"}
                </td>
                <td className="pl-4">
                  {d.recommended_action
                    ? `${actionLabel(d.recommended_action)}${d.recommended_amount ? ` ${money(d.recommended_amount)}` : ""}`
                    : d.outcome
                      ? words(d.outcome)
                      : "—"}
                </td>
                <td className="pr-3">{date(d.opened_on)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {pages.hasNextPage && (
        <button
          className="rounded border border-slate-300 px-3 py-1 text-sm disabled:opacity-50"
          disabled={pages.isFetchingNextPage}
          onClick={() => {
            void pages.fetchNextPage();
          }}
        >
          {pages.isFetchingNextPage ? "Loading…" : "Load more"}
        </button>
      )}
    </section>
  );
}
