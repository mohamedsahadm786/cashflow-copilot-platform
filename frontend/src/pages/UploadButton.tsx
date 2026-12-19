import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { ApiError, api, unwrap, type Schemas } from "../api/client";
import { can, useMe } from "./AppLayout";

const MAX_BYTES = 10 * 1024 * 1024; // the API refuses more (BLUEPRINT 5.4, approved 15 Nov)

function summary(r: Schemas["UploadResult"]): string {
  if (!r.created) return "This exact file was already loaded: nothing changed.";
  if (r.matching === "running")
    return (
      `Loaded ${r.format.toUpperCase()}: ${r.line_count} lines, ${r.credit_count} payments. ` +
      "Matching is still running: the payments appear in the queue as they are decided."
    );
  return (
    `Loaded ${r.format.toUpperCase()}: ${r.line_count} lines, ${r.credit_count} payments → ` +
    `${r.auto_applied} applied automatically, ${r.review} for review, ${r.unmatched} unmatched.`
  );
}

/** Upload one bank file (MT940, camt.053 or CSV). The server matches its payments at once. */
export function UploadButton() {
  const me = useMe();
  const input = useRef<HTMLInputElement>(null);
  const queryClient = useQueryClient();
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const upload = useMutation({
    mutationFn: async (file: File) =>
      unwrap(
        await api.POST("/api/v1/bank-statements", {
          params: { query: { file_name: file.name } },
          body: file as unknown as string,
          bodySerializer: (b: unknown) => b as BodyInit,
          headers: { "Content-Type": "application/octet-stream" },
        }),
      ),
    onSuccess: (r) => {
      setMessage({ ok: true, text: summary(r) });
      void queryClient.invalidateQueries({ queryKey: ["bank-lines"] });
      void queryClient.invalidateQueries({ queryKey: ["invoices"] });
    },
    onError: (e) => {
      setMessage({
        ok: false,
        text: e instanceof ApiError ? `${e.problem.title}. ${e.problem.detail ?? ""}` : e.message,
      });
    },
  });

  // P1-07: only for roles the server lets upload (a tenant_admin configures, staff upload).
  if (!can(me.data, "upload_and_match")) return null;

  return (
    <div className="flex flex-col items-end gap-1">
      <input
        ref={input}
        type="file"
        aria-label="Bank file"
        accept=".mt940,.sta,.txt,.xml,.csv"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = ""; // the same file can be picked again
          if (!file) return;
          if (file.size > MAX_BYTES) {
            setMessage({ ok: false, text: "The file is larger than 10 MB." });
            return;
          }
          setMessage(null);
          upload.mutate(file);
        }}
      />
      <button
        disabled={upload.isPending}
        onClick={() => input.current?.click()}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
      >
        {upload.isPending ? "Uploading…" : "Upload bank file"}
      </button>
      {message && (
        <p
          role="status"
          className={`max-w-xs text-right text-xs ${message.ok ? "text-emerald-700" : "text-red-700"}`}
        >
          {message.text}
        </p>
      )}
    </div>
  );
}
