import { useInfiniteQuery, useQuery } from "@tanstack/react-query";

import { api, unwrap } from "../api/client";

/** The tamper-evident audit log (BLUEPRINT 5.7, phase 1.5): newest first, with the chain check.
 *  Controllers and tenant admins only (the API refuses everyone else). */
export function AuditPage() {
  const entries = useInfiniteQuery({
    queryKey: ["audit"],
    initialPageParam: null as number | null,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/audit", {
          params: { query: { limit: 50, ...(pageParam ? { before_seq: pageParam } : {}) } },
        }),
      ),
    getNextPageParam: (last) => last.next_before_seq,
  });
  const verify = useQuery({
    queryKey: ["audit", "verify"],
    queryFn: async () => unwrap(await api.GET("/api/v1/audit/verify")),
  });
  const rows = entries.data?.pages.flatMap((p) => p.entries) ?? [];

  return (
    <section aria-label="Audit log" className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-lg font-semibold text-slate-900">Audit log</h1>
        {verify.data && (
          <span
            role="status"
            className={`rounded px-2 py-0.5 text-sm ${
              verify.data.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-700"
            }`}
          >
            {verify.data.ok
              ? `Chain intact: ${verify.data.rows_checked} entries checked`
              : `Chain broken at entry ${verify.data.broken_at_seq ?? "?"}: ${verify.data.reason ?? ""}`}
          </span>
        )}
      </div>
      {entries.error && (
        <p role="alert" className="text-sm text-red-700">
          {entries.error.message}
        </p>
      )}
      <div className="overflow-x-auto rounded-lg bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500">
            <tr>
              <th className="px-3 py-2">#</th>
              <th className="px-3 py-2">When (UTC)</th>
              <th className="px-3 py-2">Who</th>
              <th className="px-3 py-2">What</th>
              <th className="px-3 py-2">Details</th>
              <th className="px-3 py-2">Hash</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((e) => (
              <tr key={e.seq} className="border-t border-slate-100 align-top">
                <td className="px-3 py-2 text-slate-500">{e.seq}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {e.occurred_at.slice(0, 19).replace("T", " ")}
                </td>
                <td className="px-3 py-2">
                  {e.actor_type === "user" ? (e.actor_name ?? e.actor_id) : e.actor_type}
                </td>
                <td className="px-3 py-2 font-mono text-xs">{e.action}</td>
                <td className="max-w-md px-3 py-2 text-xs break-words text-slate-600">
                  {JSON.stringify(e.details)}
                </td>
                <td className="px-3 py-2 font-mono text-xs text-slate-500">
                  {e.hash.slice(0, 12)}…
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {entries.hasNextPage && (
        <button
          disabled={entries.isFetchingNextPage}
          onClick={() => {
            void entries.fetchNextPage();
          }}
          className="rounded border border-slate-300 bg-white px-3 py-1 text-sm"
        >
          {entries.isFetchingNextPage ? "Loading…" : "Older entries"}
        </button>
      )}
    </section>
  );
}
