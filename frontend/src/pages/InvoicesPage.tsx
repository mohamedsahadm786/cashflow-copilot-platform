import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap, type Schemas } from "../api/client";
import { date, money, statusLabel } from "../format";

type Status = Schemas["InvoiceStatus"];
type Invoice = Schemas["InvoiceOut"];
const FILTERS: (Status | "all")[] = ["all", "open", "partially_paid", "paid"];

// 4.3: the latest e-invoice submission's status, from the ASP's MLS. Technical only:
// "Accepted" means the buyer's side has the e-invoice, never that it is paid.
const EINVOICE: Record<string, { label: string; tone: string; title: string }> = {
  submitted: {
    label: "Submitted",
    tone: "bg-slate-100 text-slate-700",
    title: "Sent to the ASP; no status yet",
  },
  received: {
    label: "Received",
    tone: "bg-slate-100 text-slate-700",
    title: "The ASP received it (MLS AB); waiting for the final status",
  },
  accepted: {
    label: "Accepted",
    tone: "bg-emerald-100 text-emerald-900",
    title: "Delivered to the buyer's side (MLS AP). Not a payment.",
  },
  rejected: {
    label: "Rejected",
    tone: "bg-red-100 text-red-900",
    title: "The ASP rejected it (MLS RE): fix and resend",
  },
};

export function EInvoiceBadge({ invoice }: { invoice: Invoice }) {
  if (!invoice.einvoice_status) return <span className="text-xs text-slate-400">—</span>;
  const shown = EINVOICE[invoice.einvoice_status];
  if (!shown) return <span className="text-xs">{invoice.einvoice_status}</span>;
  return (
    <span className="space-x-1">
      <span title={shown.title} className={`rounded px-1.5 py-0.5 text-xs ${shown.tone}`}>
        {shown.label}
      </span>
      {invoice.einvoice_status === "rejected" && invoice.einvoice_reason && (
        <span className="text-xs text-red-800">{invoice.einvoice_reason}</span>
      )}
    </span>
  );
}

export function InvoicesPage({
  initialStatus,
  customerId,
}: { initialStatus?: Status; customerId?: string } = {}) {
  const [status, setStatus] = useState<Status | "all">(initialStatus ?? "all");
  const invoices = useInfiniteQuery({
    queryKey: ["invoices", status, customerId ?? null],
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/invoices", {
          params: {
            query: {
              limit: 50,
              ...(status === "all" ? {} : { status }),
              ...(customerId ? { customer_id: customerId } : {}),
              ...(pageParam ? { after: pageParam } : {}),
            },
          },
        }),
      ),
    getNextPageParam: (last) => last.next_after,
  });
  const rows = invoices.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-label="Invoices" className="space-y-3">
      <div className="flex items-center gap-3">
        <h1 className="text-lg font-semibold text-slate-900">Invoices</h1>
        {customerId && (
          <span data-testid="customer-filter" className="text-sm text-slate-600">
            One customer (from the dashboard) ·{" "}
            <a className="underline" href="/invoices">
              all customers
            </a>
          </span>
        )}
        <select
          aria-label="Status"
          className="rounded border border-slate-300 px-2 py-1 text-sm"
          value={status}
          onChange={(e) => {
            setStatus(e.target.value as Status | "all");
          }}
        >
          {FILTERS.map((f) => (
            <option key={f} value={f}>
              {f === "all" ? "All" : statusLabel(f)}
            </option>
          ))}
        </select>
      </div>
      {invoices.error && (
        <p role="alert" className="text-sm text-red-700">
          {invoices.error.message}
        </p>
      )}
      <div className="overflow-x-auto rounded-lg bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500">
            <tr>
              <th className="px-3 py-2">Number</th>
              <th className="px-3 py-2">Customer</th>
              <th className="px-3 py-2">Issued</th>
              <th className="px-3 py-2">Due</th>
              <th className="px-3 py-2 text-right">Total</th>
              <th className="px-3 py-2 text-right">Open</th>
              <th className="px-3 py-2">Status</th>
              <th className="px-3 py-2">E-invoice</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((i) => (
              <tr key={i.id} className="border-t border-slate-100">
                <td className="px-3 py-2 font-mono">{i.number}</td>
                <td className="px-3 py-2">
                  {i.customer_name}
                  {/* 4.1 (the 4.0 live finding): only an invoice still to collect shows it. */}
                  {i.sales_hold && (i.status === "open" || i.status === "partially_paid") && (
                    <span
                      title="A large open deal in the CRM: reminders to this customer are paused"
                      className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-900"
                    >
                      Sales hold
                    </span>
                  )}
                </td>
                <td className="px-3 py-2">{date(i.issue_date)}</td>
                <td className="px-3 py-2">{date(i.due_date)}</td>
                <td className="px-3 py-2 text-right">{money(i.total_amount, i.currency)}</td>
                <td className="px-3 py-2 text-right">{money(i.open_amount, i.currency)}</td>
                <td className="px-3 py-2">
                  {/* P1-11: the settlement status, so a credit note never reads as paid. */}
                  {statusLabel(i.settlement_status)}
                  {i.credit_notes.map((n, k) => (
                    <div key={k} className="text-xs text-slate-500">
                      {n.number
                        ? `Credit note ${n.number} · ${money(n.amount, i.currency)}`
                        : `Credit note for ${n.dispute ?? "a dispute"}`}
                    </div>
                  ))}
                </td>
                <td className="px-3 py-2">
                  <EInvoiceBadge invoice={i} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {invoices.hasNextPage && (
        <button
          disabled={invoices.isFetchingNextPage}
          onClick={() => {
            void invoices.fetchNextPage();
          }}
          className="rounded border border-slate-300 bg-white px-3 py-1 text-sm"
        >
          {invoices.isFetchingNextPage ? "Loading…" : "Load more"}
        </button>
      )}
    </section>
  );
}
