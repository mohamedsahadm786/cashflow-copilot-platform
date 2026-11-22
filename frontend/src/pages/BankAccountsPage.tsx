import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type SubmitEvent } from "react";

import { api, unwrap } from "../api/client";

/** The tenant's own bank accounts (phases 2.4c/2.4d). A bank file is loaded only if its
 *  statement is for one of these; any other is refused and becomes a task. Tenant admins only
 *  (the API refuses everyone else). */
export function BankAccountsPage() {
  const queryClient = useQueryClient();
  const [iban, setIban] = useState("");
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);

  const accounts = useQuery({
    queryKey: ["bank-accounts"],
    queryFn: async () => unwrap(await api.GET("/api/v1/bank-accounts")),
  });
  const done = () => {
    setError(null);
    void queryClient.invalidateQueries({ queryKey: ["bank-accounts"] });
  };
  const fail = (e: Error) => {
    setError(e.message); // an ApiError's message is the problem's detail or title
  };
  const add = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/bank-accounts", {
          body: { iban, label: label.trim() === "" ? null : label.trim() },
        }),
      ),
    onSuccess: () => {
      setIban("");
      setLabel("");
      done();
    },
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: async (id: string) => {
      const r = await api.DELETE("/api/v1/bank-accounts/{account_id}", {
        params: { path: { account_id: id } },
      });
      if (r.error !== undefined) unwrap(r);
    },
    onSuccess: done,
    onError: fail,
  });

  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    add.mutate();
  };
  const rows = accounts.data?.accounts ?? [];

  return (
    <section aria-label="Bank accounts" className="max-w-3xl space-y-4">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">Bank accounts</h1>
        <p className="text-sm text-slate-600">
          Only statements for these accounts are loaded. A file for any other account is refused and
          shows up as a task.
        </p>
      </div>

      <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col text-sm text-slate-700">
          IBAN
          <input
            value={iban}
            onChange={(e) => {
              setIban(e.target.value);
            }}
            required
            placeholder="AE07 0330 0001 1012 3456 001"
            className="w-72 rounded border border-slate-300 px-2 py-1 font-mono"
          />
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          Label (optional)
          <input
            value={label}
            onChange={(e) => {
              setLabel(e.target.value);
            }}
            maxLength={100}
            className="w-48 rounded border border-slate-300 px-2 py-1"
          />
        </label>
        <button
          type="submit"
          disabled={add.isPending}
          className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
        >
          {add.isPending ? "Adding…" : "Add account"}
        </button>
      </form>

      {(error ?? accounts.error) && (
        <p role="alert" className="text-sm text-red-700">
          {error ?? accounts.error?.message}
        </p>
      )}

      <div className="overflow-x-auto rounded-lg bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500">
            <tr>
              <th className="px-3 py-2">IBAN</th>
              <th className="px-3 py-2">Label</th>
              <th className="px-3 py-2">Added (UTC)</th>
              <th className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && !accounts.isLoading && (
              <tr>
                <td colSpan={4} className="px-3 py-3 text-slate-500">
                  No account yet: no bank file can be loaded until one is added.
                </td>
              </tr>
            )}
            {rows.map((a) => (
              <tr key={a.id} className="border-t border-slate-100">
                <td className="px-3 py-2 font-mono">{a.iban}</td>
                <td className="px-3 py-2">{a.label ?? "—"}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {a.created_at.slice(0, 16).replace("T", " ")}
                </td>
                <td className="px-3 py-2 text-right">
                  <button
                    disabled={remove.isPending}
                    onClick={() => {
                      remove.mutate(a.id);
                    }}
                    className="text-sm text-red-700 underline disabled:opacity-50"
                  >
                    Remove {a.iban.slice(-4)}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
