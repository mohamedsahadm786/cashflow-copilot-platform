import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useState } from "react";

import { api, unwrap, type Schemas } from "../api/client";
import { date, method, money, statusLabel } from "../format";
import { useMe } from "./AppLayout";
import { LineDetail } from "./LineDetail";
import { UploadButton } from "./UploadButton";

type Counts = Schemas["QueueCounts"];
type LineStatus = Schemas["BankLineStatus"];

interface Tab {
  key: keyof Counts;
  label: string;
  query: { status?: LineStatus; waiting_for?: "me" };
}

/** A controller's inbox comes first (Doubt 44): what waits for *their* final approval. */
const INBOX: Tab = {
  key: "waiting_for_me",
  label: "Waiting for my approval",
  query: { waiting_for: "me" },
};
const TABS: Tab[] = [
  { key: "review", label: "Waiting for review", query: { status: "review" } },
  { key: "unmatched", label: "Unmatched", query: { status: "unmatched" } },
  { key: "auto_applied", label: "Applied automatically", query: { status: "auto_applied" } },
  { key: "applied", label: "Applied", query: { status: "applied" } },
];
const APPROVERS = new Set(["controller", "tenant_admin"]);

/** Controllers (and admins) get their approval inbox as the first tab; others don't. */
export function tabsFor(role: string | undefined): Tab[] {
  return role !== undefined && APPROVERS.has(role) ? [INBOX, ...TABS] : TABS;
}

export interface DateRange {
  from: string; // "YYYY-MM-DD", or "" for no limit
  to: string;
}

function dates(range: DateRange) {
  return { ...(range.from ? { from: range.from } : {}), ...(range.to ? { to: range.to } : {}) };
}

function useCounts(range: DateRange, enabled: boolean) {
  return useQuery({
    queryKey: ["bank-lines", "counts", range],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/bank-lines/counts", { params: { query: dates(range) } })),
    enabled,
  });
}

function useLines(tab: Tab, range: DateRange, enabled: boolean) {
  return useQuery({
    queryKey: ["bank-lines", tab.key, range],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/bank-lines", {
          params: { query: { ...tab.query, ...dates(range), limit: 200 } },
        }),
      ),
    enabled,
  });
}

/** The cash review queue: payments on the left, the chosen one on the right. */
export function QueuePage() {
  const me = useMe();
  const tabs = tabsFor(me.data?.role);
  const [chosen, setChosen] = useState<Tab | null>(null);
  const tab = chosen ?? tabs[0] ?? INBOX;
  const [range, setRange] = useState<DateRange>({ from: "", to: "" });
  const badRange = range.from !== "" && range.to !== "" && range.from > range.to;
  const counts = useCounts(range, !badRange);
  const lines = useLines(tab, range, !badRange && me.data !== undefined);
  const { lineId } = useParams({ strict: false });

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <section aria-label="Payments">
        <div className="mb-3 flex flex-wrap items-end gap-3 text-sm">
          <label className="flex flex-col text-xs text-slate-600">
            From
            <input
              type="date"
              aria-label="From date"
              className="rounded border border-slate-300 px-2 py-1 text-sm"
              value={range.from}
              onChange={(e) => {
                setRange({ ...range, from: e.target.value });
              }}
            />
          </label>
          <label className="flex flex-col text-xs text-slate-600">
            To
            <input
              type="date"
              aria-label="To date"
              className="rounded border border-slate-300 px-2 py-1 text-sm"
              value={range.to}
              onChange={(e) => {
                setRange({ ...range, to: e.target.value });
              }}
            />
          </label>
          {(range.from || range.to) && (
            <button
              className="text-slate-600 underline"
              onClick={() => {
                setRange({ from: "", to: "" });
              }}
            >
              Clear dates
            </button>
          )}
          <div className="ml-auto">
            <UploadButton />
          </div>
        </div>
        {badRange && (
          <p role="alert" className="mb-2 text-sm text-red-700">
            &quot;From&quot; is after &quot;To&quot;.
          </p>
        )}
        <div className="mb-3 flex flex-wrap gap-2" role="tablist">
          {tabs.map((t) => {
            const n = counts.data?.[t.key];
            const active = t.key === tab.key;
            const badge = active
              ? "bg-white text-slate-900"
              : t.key === "waiting_for_me" && n !== undefined && n > 0
                ? "bg-red-600 text-white"
                : "bg-slate-200 text-slate-700";
            return (
              <button
                key={t.key}
                role="tab"
                aria-selected={active}
                onClick={() => {
                  setChosen(t);
                }}
                className={`flex items-center gap-2 rounded-full px-3 py-1 text-sm ${
                  active
                    ? "bg-slate-900 text-white"
                    : "bg-white text-slate-700 ring-1 ring-slate-200"
                }`}
              >
                {t.label}
                {n !== undefined && (
                  <span
                    data-testid={`count-${t.key}`}
                    className={`min-w-6 rounded-full px-1.5 text-center text-xs font-semibold ${badge}`}
                  >
                    {n}
                  </span>
                )}
              </button>
            );
          })}
        </div>
        {lines.isLoading && <p className="text-sm text-slate-500">Loading…</p>}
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
