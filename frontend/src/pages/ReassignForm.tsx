import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type SubmitEvent } from "react";

import { ApiError, api, newIdempotencyKey, unwrap, type Schemas } from "../api/client";
import { money } from "../format";

interface Row {
  invoiceId: string;
  amount: string;
}

/** Cents as an integer: sums of amounts without floating-point error. */
function cents(amount: string): number {
  const [whole = "0", frac = ""] = amount.trim().split(".");
  return Number(whole) * 100 + Number(frac.padEnd(2, "0").slice(0, 2));
}

/** A person picks the invoices for a payment. The result is a new proposal that a second
 *  person approves under the normal limits: no money moves here (BLUEPRINT 11.2). */
export function ReassignForm({
  line,
  onDone,
  onCancel,
}: {
  line: Schemas["BankLineDetail"];
  onDone: (message: string) => void;
  onCancel: () => void;
}) {
  const queryClient = useQueryClient();
  const [rows, setRows] = useState<Row[]>(() => {
    const candidates = line.tasks.flatMap((t) => t.candidates);
    const first = candidates[0];
    return first
      ? [{ invoiceId: first.invoice_id, amount: first.open }]
      : [{ invoiceId: "", amount: "" }];
  });
  const [comment, setComment] = useState("");
  const [error, setError] = useState<string | null>(null);

  const open = useQuery({
    queryKey: ["invoices", "matchable"],
    queryFn: async () => {
      const [a, b] = await Promise.all([
        api.GET("/api/v1/invoices", { params: { query: { status: "open", limit: 200 } } }),
        api.GET("/api/v1/invoices", {
          params: { query: { status: "partially_paid", limit: 200 } },
        }),
      ]);
      return [...unwrap(a).items, ...unwrap(b).items].sort((x, y) =>
        x.number.localeCompare(y.number),
      );
    },
  });
  const byId = useMemo(() => new Map((open.data ?? []).map((i) => [i.id, i])), [open.data]);

  const total = rows.reduce(
    (s, r) => s + (/^\d+(\.\d{1,2})?$/.test(r.amount) ? cents(r.amount) : 0),
    0,
  );
  const left = cents(line.unapplied_amount);

  const match = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/bank-lines/{line_id}/match", {
          params: {
            path: { line_id: line.id },
            header: { "Idempotency-Key": newIdempotencyKey() },
          },
          body: {
            allocations: rows.map((r) => ({ invoice_id: r.invoiceId, amount: r.amount })),
            comment: comment || null,
          },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["bank-lines"] });
      void queryClient.invalidateQueries({ queryKey: ["bank-line", line.id] });
      onDone("Your match is saved. A second person must approve it before any money moves.");
    },
    onError: (e) => {
      setError(e instanceof ApiError ? `${e.problem.title}. ${e.problem.detail ?? ""}` : e.message);
    },
  });

  function submit(e: SubmitEvent) {
    e.preventDefault();
    setError(null);
    if (
      rows.some((r) => !r.invoiceId || !/^\d+(\.\d{1,2})?$/.test(r.amount) || cents(r.amount) === 0)
    ) {
      setError("Pick an invoice and an amount (up to 2 decimals) on every row.");
      return;
    }
    if (total > left) {
      setError(`That is more than the ${money(line.unapplied_amount)} left of this payment.`);
      return;
    }
    match.mutate();
  }

  return (
    <form
      onSubmit={submit}
      aria-label="Match by hand"
      className="space-y-3 rounded-lg border border-slate-200 p-4"
    >
      <h3 className="text-sm font-semibold text-slate-900">Match by hand</h3>
      {rows.map((r, i) => (
        <div key={i} className="flex gap-2">
          <select
            aria-label={`Invoice ${i + 1}`}
            className="min-w-0 flex-1 rounded border border-slate-300 px-2 py-1 text-sm"
            value={r.invoiceId}
            onChange={(e) => {
              const inv = byId.get(e.target.value);
              setRows(
                rows.map((x, j) =>
                  j === i ? { invoiceId: e.target.value, amount: inv?.open_amount ?? x.amount } : x,
                ),
              );
            }}
          >
            <option value="">Choose an invoice…</option>
            {open.data?.map((inv) => (
              <option key={inv.id} value={inv.id}>
                {inv.number} · {inv.customer_name} · {money(inv.open_amount)} open
              </option>
            ))}
          </select>
          <input
            aria-label={`Amount ${i + 1}`}
            className="w-36 rounded border border-slate-300 px-2 py-1 text-right text-sm"
            inputMode="decimal"
            value={r.amount}
            onChange={(e) => {
              setRows(rows.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)));
            }}
          />
          {rows.length > 1 && (
            <button
              type="button"
              aria-label={`Remove row ${i + 1}`}
              className="px-2 text-slate-500"
              onClick={() => {
                setRows(rows.filter((_, j) => j !== i));
              }}
            >
              ×
            </button>
          )}
        </div>
      ))}
      <button
        type="button"
        className="text-sm text-slate-700 underline"
        onClick={() => {
          setRows([...rows, { invoiceId: "", amount: "" }]);
        }}
      >
        + another invoice
      </button>
      <p className="text-sm text-slate-600">
        Total {money((total / 100).toFixed(2))} of {money(line.unapplied_amount)} left
      </p>
      <textarea
        aria-label="Why (optional)"
        placeholder="Why (optional): e.g. the customer's remittance email names these invoices"
        className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
        maxLength={2000}
        value={comment}
        onChange={(e) => {
          setComment(e.target.value);
        }}
      />
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <button
          type="submit"
          disabled={match.isPending}
          className="rounded bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
        >
          Save match for approval
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="rounded border border-slate-300 px-4 py-2 text-sm"
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
