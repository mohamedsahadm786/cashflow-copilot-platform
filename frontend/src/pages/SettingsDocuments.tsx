import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type SubmitEvent } from "react";

import { ApiError, api, unwrap, type Schemas } from "../api/client";
import { dateTime } from "../format";
import { can, useMe } from "./AppLayout";

/**
 * Settings → Documents (P2-11, ADR-044): the contracts and policies the dispute agent cites.
 * Every role sees the list; only roles with `manage_documents` (controller, tenant admin) see
 * Upload and Delete. The API checks the same permission and every file rule (a PDF by its own
 * bytes, 10 MB, 300 pages, not password-protected, has text); the form only checks the size
 * first so a person isn't kept waiting. Indexing runs in the background: the list refreshes
 * every few seconds while anything is queued or indexing.
 */

const MAX_BYTES = 10 * 1024 * 1024; // the API refuses more (approved 21 Dec 2026)
const REFRESH_MS = 3_000;
const field = "rounded border border-slate-300 px-2 py-1 text-sm";
const button = "rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50";
const quiet = "rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100";

type Item = Schemas["DocumentItem"];
type Kind = "msa" | "policy";

function problemText(error: unknown): string {
  if (error instanceof ApiError) return error.problem.detail ?? error.problem.title;
  return error instanceof Error ? error.message : "Can't reach the server";
}

/** Indexing… / Ready: 31 sections / Failed: reason. */
export function StatusChip({ item }: { item: Item }) {
  if (item.status === "ready") {
    return (
      <span className="rounded bg-emerald-50 px-2 py-0.5 text-xs text-emerald-800">
        Ready: {item.sections ?? 0} sections
      </span>
    );
  }
  if (item.status === "failed") {
    return (
      <span className="rounded bg-red-50 px-2 py-0.5 text-xs text-red-800">
        Failed: {item.reason ?? "unknown reason"}
      </span>
    );
  }
  return (
    <span className="rounded bg-amber-50 px-2 py-0.5 text-xs text-amber-900">
      {item.status === "queued" ? "Waiting to index…" : "Indexing…"}
    </span>
  );
}

export function DocumentsTab() {
  const me = useMe();
  const manage = can(me.data, "manage_documents");
  const queryClient = useQueryClient();
  const docs = useQuery({
    queryKey: ["documents"],
    queryFn: async () => unwrap(await api.GET("/api/v1/documents")),
    refetchInterval: (q) => (q.state.data?.indexing ? REFRESH_MS : false),
  });
  const remove = useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/documents/{item_id}", { params: { path: { item_id: id } } }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void queryClient.invalidateQueries({ queryKey: ["checklist"] });
    },
  });

  if (docs.error) {
    return (
      <p role="alert" className="text-sm text-red-700">
        {problemText(docs.error)}
      </p>
    );
  }
  if (!docs.data) return <p className="text-sm text-slate-500">Loading…</p>;
  const items = docs.data.items;
  const policies = items.filter((i) => i.kind === "policy" && i.status === "ready");

  return (
    <div className="max-w-5xl space-y-4">
      <p className="text-sm text-slate-600">
        The dispute agent cites these: each customer&apos;s contract and your company policies.
      </p>
      {manage && <UploadForm policies={policies} />}
      {remove.error && (
        <p role="alert" className="text-sm text-red-700">
          {problemText(remove.error)}
        </p>
      )}
      {items.length === 0 ? (
        <p className="text-sm text-slate-500">
          No contracts or policies yet. Until there are, the dispute agent finds no clause to cite.
        </p>
      ) : (
        <div className="overflow-x-auto rounded-lg bg-white ring-1 ring-slate-200">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs text-slate-500">
              <tr>
                <th className="px-3 py-2">Document</th>
                <th className="px-3 py-2">Kind</th>
                <th className="px-3 py-2">Customer</th>
                <th className="px-3 py-2">Pages</th>
                <th className="px-3 py-2">Status</th>
                <th className="px-3 py-2">Uploaded</th>
                {manage && <th className="px-3 py-2" />}
              </tr>
            </thead>
            <tbody>
              {items.map((i) => (
                <tr key={i.id} className="border-t border-slate-100">
                  <td className="px-3 py-2">
                    <div className="font-medium text-slate-900">{i.title}</div>
                    {i.file_name && <div className="text-xs text-slate-500">{i.file_name}</div>}
                  </td>
                  <td className="px-3 py-2">{i.kind === "msa" ? "Contract" : "Policy"}</td>
                  <td className="px-3 py-2">{i.customer_name ?? "—"}</td>
                  <td className="px-3 py-2">{i.pages ?? "—"}</td>
                  <td className="px-3 py-2">
                    <StatusChip item={i} />
                  </td>
                  <td className="px-3 py-2 text-xs text-slate-600">
                    {i.uploaded_by ?? "Demo data"}
                    <br />
                    {dateTime(i.uploaded_at)}
                  </td>
                  {manage && (
                    <td className="px-3 py-2 text-right">
                      {(i.status === "ready" || i.status === "failed") && (
                        <button
                          className={quiet}
                          disabled={remove.isPending}
                          aria-label={`${i.status === "failed" ? "Dismiss" : "Delete"} ${i.title}`}
                          onClick={() => {
                            const ask =
                              i.status === "failed"
                                ? `Remove the failed upload "${i.title}" from the list?`
                                : `Delete "${i.title}"? The dispute agent will no longer cite it.`;
                            if (globalThis.confirm(ask)) remove.mutate(i.id);
                          }}
                        >
                          {i.status === "failed" ? "Dismiss" : "Delete"}
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function UploadForm({ policies }: { policies: Item[] }) {
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [kind, setKind] = useState<Kind>("msa");
  const [customerId, setCustomerId] = useState("");
  const [replaces, setReplaces] = useState("");
  const [title, setTitle] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const customers = useQuery({
    queryKey: ["customers"],
    queryFn: async () => unwrap(await api.GET("/api/v1/customers")),
  });
  const chosen = customers.data?.items.find((c) => c.id === customerId);

  const upload = useMutation({
    mutationFn: async (f: File) =>
      unwrap(
        await api.POST("/api/v1/documents", {
          params: {
            query: {
              kind,
              file_name: f.name,
              customer_id: kind === "msa" ? customerId : undefined,
              replaces_document_id: kind === "policy" && replaces ? replaces : undefined,
              title: title.trim() || undefined,
            },
          },
          body: f as unknown as string,
          bodySerializer: (b: unknown) => b as BodyInit,
          headers: { "Content-Type": "application/octet-stream" },
        }),
      ),
    onSuccess: (r) => {
      setMessage(
        r.status === "failed"
          ? { ok: false, text: `Failed: ${r.reason ?? "unknown reason"}` }
          : { ok: true, text: "Uploaded. It is ready once its status says Ready." },
      );
      setFile(null);
      setTitle("");
      setReplaces("");
      if (input.current) input.current.value = "";
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void queryClient.invalidateQueries({ queryKey: ["checklist"] });
    },
    onError: (e) => {
      setMessage({ ok: false, text: problemText(e) });
    },
  });

  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (!file) {
      setMessage({ ok: false, text: "Pick a PDF file." });
      return;
    }
    if (file.size > MAX_BYTES) {
      setMessage({ ok: false, text: "The file is larger than 10 MB." });
      return;
    }
    if (kind === "msa" && !customerId) {
      setMessage({ ok: false, text: "Pick the customer this contract is with." });
      return;
    }
    setMessage(null);
    upload.mutate(file);
  };

  return (
    <form
      onSubmit={submit}
      aria-label="Upload a document"
      className="space-y-3 rounded-lg bg-white p-4 ring-1 ring-slate-200"
    >
      <h2 className="text-sm font-semibold text-slate-900">Upload a document</h2>
      <label className="block text-sm">
        PDF file (up to 10 MB, 300 pages)
        <input
          ref={input}
          type="file"
          accept=".pdf,application/pdf"
          className="mt-1 block text-sm"
          onChange={(e) => {
            setMessage(null);
            setFile(e.target.files?.[0] ?? null);
          }}
        />
      </label>
      <fieldset className="flex gap-4 text-sm">
        <legend className="sr-only">Kind</legend>
        <label className="flex items-center gap-1">
          <input
            type="radio"
            name="kind"
            checked={kind === "msa"}
            onChange={() => {
              setKind("msa");
            }}
          />
          Customer contract (MSA)
        </label>
        <label className="flex items-center gap-1">
          <input
            type="radio"
            name="kind"
            checked={kind === "policy"}
            onChange={() => {
              setKind("policy");
            }}
          />
          Company policy
        </label>
      </fieldset>
      {kind === "msa" ? (
        <label className="block text-sm">
          Customer
          <select
            className={`${field} mt-1 block w-full max-w-md`}
            value={customerId}
            onChange={(e) => {
              setCustomerId(e.target.value);
            }}
          >
            <option value="">Pick a customer…</option>
            {customers.data?.items.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          {chosen?.has_contract && (
            <span className="mt-1 block text-xs text-slate-600">
              This replaces {chosen.name}&apos;s current contract once the new one is ready.
            </span>
          )}
          {customers.data?.items.length === 0 && (
            <span className="mt-1 block text-xs text-slate-600">
              No customers yet: run the first ERP sync (Connections).
            </span>
          )}
        </label>
      ) : (
        <label className="block text-sm">
          Replaces
          <select
            className={`${field} mt-1 block w-full max-w-md`}
            value={replaces}
            onChange={(e) => {
              setReplaces(e.target.value);
            }}
          >
            <option value="">Nothing: a new policy</option>
            {policies.map((p) => (
              <option key={p.id} value={p.id}>
                {p.title}
              </option>
            ))}
          </select>
        </label>
      )}
      <label className="block text-sm">
        Title (optional)
        <input
          className={`${field} mt-1 block w-full max-w-md`}
          value={title}
          maxLength={300}
          placeholder="The PDF's own title, else its file name"
          onChange={(e) => {
            setTitle(e.target.value);
          }}
        />
      </label>
      <button type="submit" className={button} disabled={upload.isPending}>
        {upload.isPending ? "Uploading…" : "Upload"}
      </button>
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={`text-sm ${message.ok ? "text-emerald-700" : "text-red-700"}`}
        >
          {message.text}
        </p>
      )}
    </form>
  );
}
