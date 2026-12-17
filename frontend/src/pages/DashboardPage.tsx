/**
 * The AR dashboard (phase 4.6): KPI tiles (DSO, total AR, overdue AR, auto-apply rate with
 * its counts), the aging bars, the top 10 overdue customers, what waits for a person, and
 * small status breakdowns. Every number comes from `GET /api/v1/dashboard`, which sends the
 * definition and the as-of date of each block: each tile shows both, and links to the page
 * that explains it. No chart library: the bars are plain elements, and every bar has its
 * amount and count written next to it (a screen reader reads the text, not the bar).
 */
import { useQuery } from "@tanstack/react-query";
import type { MouseEvent, ReactNode } from "react";

import { api, unwrap, type Schemas } from "../api/client";
import { date, money, statusLabel, words } from "../format";
import { useMe } from "./AppLayout";
import { GettingStarted } from "./SettingsAdmin";

type Dashboard = Schemas["DashboardOut"];
type Count = Schemas["DashCount"];

export interface DashboardProps {
  asOf?: string;
  onNavigate: (to: string) => void;
}

/** A real link (href for the reader and the browser), navigated inside the app on click. */
function Go({
  to,
  onNavigate,
  children,
  label,
}: {
  to: string;
  onNavigate: (to: string) => void;
  children: ReactNode;
  label?: string;
}) {
  return (
    <a
      href={to}
      aria-label={label}
      className="text-sm text-slate-700 underline hover:text-slate-900"
      onClick={(e: MouseEvent<HTMLAnchorElement>) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
        e.preventDefault();
        onNavigate(to);
      }}
    >
      {children}
    </a>
  );
}

function Definition({ text, asOf }: { text: string; asOf: string }) {
  return (
    <details className="text-xs text-slate-500">
      <summary className="cursor-pointer select-none">Definition</summary>
      <p className="mt-1">{text}</p>
      <p className="mt-1">As of {date(asOf)}.</p>
    </details>
  );
}

function Tile(props: {
  title: string;
  value: string;
  sub: ReactNode;
  definition: string;
  asOf: string;
  to: string;
  linkText: string;
  onNavigate: (to: string) => void;
  testId: string;
}) {
  return (
    <section
      aria-label={props.title}
      data-testid={props.testId}
      className="flex flex-col gap-1 rounded-lg bg-white p-4 ring-1 ring-slate-200"
    >
      <h2 className="text-xs font-medium uppercase tracking-wide text-slate-500">{props.title}</h2>
      <p className="text-2xl font-semibold text-slate-900">{props.value}</p>
      <div className="text-sm text-slate-600">{props.sub}</div>
      <div className="mt-auto flex flex-col gap-1 pt-2">
        <Go to={props.to} onNavigate={props.onNavigate}>
          {props.linkText}
        </Go>
        <Definition text={props.definition} asOf={props.asOf} />
      </div>
    </section>
  );
}

/** "12 of 39 (30.8%)": a rate never stands without its counts. */
export function countOf(c: Count, total: number): string {
  return c.pct === null
    ? `${String(c.count)} of ${String(total)}`
    : `${String(c.count)} of ${String(total)} (${c.pct}%)`;
}

const BAR_TONES = ["bg-emerald-500", "bg-amber-400", "bg-orange-500", "bg-red-500", "bg-red-700"];

function AgingBars({ d, onNavigate }: { d: Dashboard; onNavigate: (to: string) => void }) {
  const max = Math.max(...d.aging.buckets.map((b) => Number(b.amount)), 0);
  return (
    <section
      aria-labelledby="aging-title"
      className="rounded-lg bg-white p-4 ring-1 ring-slate-200"
    >
      <h2 id="aging-title" className="text-sm font-semibold text-slate-900">
        Aging of open AR ({d.aging.currency})
      </h2>
      <ul aria-label="Aging buckets" className="mt-3 space-y-2">
        {d.aging.buckets.map((b, i) => {
          const pct = max > 0 ? (Number(b.amount) / max) * 100 : 0;
          return (
            <li
              key={b.key}
              data-testid={`bucket-${b.key}`}
              className="grid grid-cols-[9rem_1fr_14rem] items-center gap-3 text-sm"
            >
              <span className="text-slate-700">{b.label}</span>
              <span aria-hidden="true" className="h-4 rounded bg-slate-100">
                <span
                  className={`block h-4 rounded ${BAR_TONES[i] ?? "bg-slate-500"}`}
                  style={{ width: `${String(pct)}%` }}
                />
              </span>
              <span className="text-right tabular-nums text-slate-900">
                {money(b.amount, d.aging.currency)} · {b.count}{" "}
                {b.count === 1 ? "invoice" : "invoices"}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="mt-2 text-sm text-slate-600">
        Total {money(d.aging.total, d.aging.currency)} · {d.aging.total_count} open invoices
        {d.aging.other_currencies.length > 0 &&
          ` (not included: invoices in ${d.aging.other_currencies.join(", ")})`}
      </p>
      <div className="mt-2 flex flex-col gap-1">
        <Go to="/invoices?status=open" onNavigate={onNavigate}>
          Open invoices
        </Go>
        <Definition text={d.aging.definition} asOf={d.aging.as_of} />
      </div>
    </section>
  );
}

function TopOverdue({ d, onNavigate }: { d: Dashboard; onNavigate: (to: string) => void }) {
  return (
    <section aria-labelledby="top-title" className="rounded-lg bg-white p-4 ring-1 ring-slate-200">
      <h2 id="top-title" className="text-sm font-semibold text-slate-900">
        Top {d.aging.top_overdue.length} customers by overdue amount
      </h2>
      {d.aging.top_overdue.length === 0 ? (
        <p className="mt-2 text-sm text-slate-600">Nothing overdue.</p>
      ) : (
        <table className="mt-2 w-full text-sm">
          <thead className="text-left text-xs text-slate-500">
            <tr>
              <th className="py-1">Customer</th>
              <th className="py-1 text-right">Overdue</th>
              <th className="py-1 text-right">Invoices overdue</th>
              <th className="py-1 text-right">90+ days</th>
              <th className="py-1 text-right">Total open</th>
            </tr>
          </thead>
          <tbody>
            {d.aging.top_overdue.map((c) => (
              <tr key={c.customer_id} className="border-t border-slate-100">
                <td className="py-1">
                  <Go to={`/invoices?customer_id=${c.customer_id}`} onNavigate={onNavigate}>
                    {c.name}
                  </Go>
                </td>
                <td className="py-1 text-right tabular-nums">{money(c.overdue, d.currency)}</td>
                <td className="py-1 text-right tabular-nums">{c.overdue_count}</td>
                <td className="py-1 text-right tabular-nums">{money(c.over_90, d.currency)}</td>
                <td className="py-1 text-right tabular-nums">{money(c.total_open, d.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

const WAITING_LINKS: Record<string, string> = {
  payment_proposals: "/queue",
  reminder_drafts: "/collections",
  reply_drafts: "/disputes",
  disputes: "/disputes",
  emails: "/inbox",
};

function hours(h: number | null): string {
  if (h === null) return "—";
  if (h < 48) return `${String(h)} h`;
  return `${String(Math.floor(h / 24))} days`;
}

function QueueHealth({ d, onNavigate }: { d: Dashboard; onNavigate: (to: string) => void }) {
  const q = d.queues;
  return (
    <section
      aria-labelledby="queues-title"
      className="rounded-lg bg-white p-4 ring-1 ring-slate-200"
    >
      <h2 id="queues-title" className="text-sm font-semibold text-slate-900">
        Waiting for a person
      </h2>
      <table className="mt-2 w-full text-sm" data-testid="queue-health">
        <thead className="text-left text-xs text-slate-500">
          <tr>
            <th className="py-1">What</th>
            <th className="py-1 text-right">Count</th>
            <th className="py-1 text-right">Oldest</th>
          </tr>
        </thead>
        <tbody>
          {q.waiting.map((w) => (
            <tr key={w.kind} className="border-t border-slate-100">
              <td className="py-1">
                <Go to={WAITING_LINKS[w.kind] ?? "/inbox"} onNavigate={onNavigate}>
                  {w.label}
                </Go>
              </td>
              <td className="py-1 text-right tabular-nums">{w.count}</td>
              <td className="py-1 text-right tabular-nums">{hours(w.oldest_hours)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3 className="mt-4 text-xs font-medium uppercase tracking-wide text-slate-500">
        Open tasks ({q.tasks_total})
      </h3>
      <table className="mt-1 w-full text-sm" data-testid="open-tasks">
        <tbody>
          {q.tasks.length === 0 && (
            <tr>
              <td className="py-1 text-slate-600">No open tasks.</td>
            </tr>
          )}
          {q.tasks.map((t) => (
            <tr key={`${t.kind}:${t.reason}`} className="border-t border-slate-100">
              <td className="py-1">
                <Go to="/inbox" onNavigate={onNavigate}>
                  {words(t.reason)}
                </Go>
              </td>
              <td className="py-1 text-right tabular-nums">{t.count}</td>
              <td className="py-1 text-right tabular-nums">oldest {hours(t.oldest_hours)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="mt-2">
        <Definition text={q.definition} asOf={q.as_of} />
      </div>
    </section>
  );
}

function Breakdown({
  title,
  rows,
  to,
  linkText,
  onNavigate,
  testId,
}: {
  title: string;
  rows: { label: string; count: number }[];
  to: string;
  linkText: string;
  onNavigate: (to: string) => void;
  testId: string;
}) {
  return (
    <section
      aria-label={title}
      data-testid={testId}
      className="rounded-lg bg-white p-4 ring-1 ring-slate-200"
    >
      <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
      <ul className="mt-2 space-y-1 text-sm">
        {rows.length === 0 && <li className="text-slate-600">None.</li>}
        {rows.map((r) => (
          <li key={r.label} className="flex justify-between gap-3">
            <span className="text-slate-700">{r.label}</span>
            <span className="tabular-nums text-slate-900">{r.count}</span>
          </li>
        ))}
      </ul>
      <div className="mt-2">
        <Go to={to} onNavigate={onNavigate}>
          {linkText}
        </Go>
      </div>
    </section>
  );
}

const CASE_STATUS: Record<string, string> = {
  active: "Active",
  paused: "Paused",
  waiting_approval: "Waiting for approval",
  closed: "Closed",
  stopped: "Stopped",
};

export function caseRows(d: Dashboard): { label: string; count: number }[] {
  const acc = new Map<string, number>();
  for (const c of d.queues.collections) {
    const base = CASE_STATUS[c.status] ?? c.status;
    const label = c.paused_reason ? `${base}: ${words(c.paused_reason)}` : base;
    acc.set(label, (acc.get(label) ?? 0) + c.count);
  }
  return [...acc.entries()].map(([label, count]) => ({ label, count }));
}

export function DashboardPage({ asOf, onNavigate }: DashboardProps) {
  const me = useMe();
  const dash = useQuery({
    queryKey: ["dashboard", asOf ?? null],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/dashboard", {
          params: { query: asOf ? { as_of: asOf } : {} },
        }),
      ),
  });
  if (dash.error) {
    return (
      <p role="alert" className="text-sm text-red-700">
        {dash.error.message}
      </p>
    );
  }
  if (!dash.data) return <p className="text-sm text-slate-600">Loading the dashboard…</p>;
  const d = dash.data;
  const cash = d.cash;

  return (
    <div className="space-y-4">
      {/* 6.6c: a new company's checklist, for its tenant admins only (from real state). */}
      {me.data?.role === "tenant_admin" && <GettingStarted onNavigate={onNavigate} />}
      <div className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-lg font-semibold text-slate-900">Dashboard</h1>
        <p className="text-sm text-slate-600" data-testid="as-of">
          As of {date(d.as_of)} (UAE) · amounts in {d.currency}
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Tile
          testId="tile-dso"
          title="DSO"
          value={d.dso.days === null ? "—" : `${d.dso.days} days`}
          sub={
            d.dso.days === null ? (
              d.dso.reason
            ) : (
              <>
                {money(d.dso.ar_open, d.currency)} open ÷ {money(d.dso.invoiced, d.currency)}{" "}
                invoiced ({d.dso.invoiced_count} invoices, {date(d.dso.window_from)}–
                {date(d.dso.window_to)}) × {d.dso.period_days}
              </>
            )
          }
          definition={d.dso.definition}
          asOf={d.dso.as_of}
          to="/invoices?status=open"
          linkText="Open invoices"
          onNavigate={onNavigate}
        />
        <Tile
          testId="tile-ar"
          title="Total AR"
          value={money(d.ar.total_open, d.currency)}
          sub={`${String(d.ar.open_count)} open invoices`}
          definition={d.ar.definition}
          asOf={d.ar.as_of}
          to="/invoices?status=open"
          linkText="Open invoices"
          onNavigate={onNavigate}
        />
        <Tile
          testId="tile-overdue"
          title="Overdue AR"
          value={money(d.ar.overdue, d.currency)}
          sub={`${String(d.ar.overdue_count)} invoices past due`}
          definition={d.ar.definition}
          asOf={d.ar.as_of}
          to="/collections"
          linkText="Collection cases"
          onNavigate={onNavigate}
        />
        <Tile
          testId="tile-auto"
          title={words(cash.label)}
          value={cash.auto_apply_rate === null ? "—" : `${cash.auto_apply_rate}%`}
          sub={
            cash.total === 0 ? (
              cash.reason
            ) : (
              <>
                {countOf(cash.auto_applied_r1, cash.total)} payments applied by rule R1 ·{" "}
                {countOf(cash.waiting_review, cash.total)} waiting ·{" "}
                {countOf(cash.unmatched, cash.total)} unmatched
                {cash.excluded_not_customer > 0 &&
                  ` · ${String(cash.excluded_not_customer)} not customer payments (left out)`}
              </>
            )
          }
          definition={cash.definition}
          asOf={cash.as_of}
          to="/queue"
          linkText="Review queue"
          onNavigate={onNavigate}
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <AgingBars d={d} onNavigate={onNavigate} />
        <TopOverdue d={d} onNavigate={onNavigate} />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <QueueHealth d={d} onNavigate={onNavigate} />
        <section
          aria-labelledby="cash-title"
          className="rounded-lg bg-white p-4 ring-1 ring-slate-200"
        >
          <h2 id="cash-title" className="text-sm font-semibold text-slate-900">
            Cash application, value dates {date(cash.window_from)}–{date(cash.window_to)}
          </h2>
          <ul className="mt-2 space-y-1 text-sm" data-testid="cash-split">
            {(
              [
                ["Applied automatically (rule R1)", cash.auto_applied_r1],
                ["Applied automatically (other)", cash.auto_applied_other],
                ["Suggested, approved by a person", cash.approved_suggestion],
                ["Matched by hand", cash.matched_by_hand],
                ["Waiting for review", cash.waiting_review],
                ["Unmatched", cash.unmatched],
                ["Not matched yet", cash.not_yet_matched],
              ] as const
            ).map(([label, c]) => (
              <li key={label} className="flex justify-between gap-3">
                <span className="text-slate-700">{label}</span>
                <span className="tabular-nums text-slate-900">{countOf(c, cash.total)}</span>
              </li>
            ))}
            <li className="flex justify-between gap-3 text-slate-500">
              <span>Not customer payments (left out of the total)</span>
              <span className="tabular-nums">{cash.excluded_not_customer}</span>
            </li>
          </ul>
          <div className="mt-2 flex flex-col gap-1">
            <Go to="/queue" onNavigate={onNavigate}>
              Review queue
            </Go>
            <Definition text={cash.definition} asOf={cash.as_of} />
          </div>
        </section>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Breakdown
          testId="disputes-breakdown"
          title="Disputes by status"
          rows={d.queues.disputes.map((s) => ({ label: statusLabel(s.status), count: s.count }))}
          to="/disputes"
          linkText="Disputes"
          onNavigate={onNavigate}
        />
        <Breakdown
          testId="collections-breakdown"
          title="Collection cases"
          rows={caseRows(d)}
          to="/collections"
          linkText="Collections"
          onNavigate={onNavigate}
        />
        <Breakdown
          testId="einvoice-breakdown"
          title={`E-invoices submitted ${date(d.queues.einvoice.window_from)}–${date(d.queues.einvoice.window_to)}`}
          rows={d.queues.einvoice.by_status.map((s) => ({
            label: statusLabel(s.status),
            count: s.count,
          }))}
          to="/invoices"
          linkText="Invoices (e-invoice column)"
          onNavigate={onNavigate}
        />
      </div>
    </div>
  );
}
