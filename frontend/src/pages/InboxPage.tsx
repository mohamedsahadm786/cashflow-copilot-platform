import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type SubmitEvent } from "react";

import { api, unwrap } from "../api/client";
import { dateTime, statusLabel, words } from "../format";
import { useMe } from "./AppLayout";
import { OriginalEmail } from "./OriginalEmail";

const PAGE = 50;

/** The inbox's reason codes (`cashflow.inbox`), as a person reads them. */
export const REASON_LABELS: Record<string, string> = {
  unverified_sender: "Unknown sender",
  classifier_refused: "Classifier gave no answer",
  facts_rejected: "Facts did not check out",
  too_large: "Too large to read",
  spam: "Sorted as spam",
  needs_review: "Needs review",
  sales_hold: "Sales hold",
  check_deal_currency: "Sales hold: check the currency",
};

/** Who may release a sales hold (the API checks it too: `release_sales_hold`). */
const RELEASERS = new Set(["controller", "tenant_admin"]);

/** 4.0: release a sales hold after confirming with the account owner. One comment, one
 *  request; the server records who, when and why, and closes the task. */
export function ReleaseHold({ holdId }: { holdId: string }) {
  const me = useMe();
  const queryClient = useQueryClient();
  const [comment, setComment] = useState("");
  const release = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/sales-holds/{hold_id}/release", {
          params: { path: { hold_id: holdId } },
          body: { comment: comment.trim() },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["inbox", "tasks"] });
      void queryClient.invalidateQueries({ queryKey: ["invoices"] });
    },
  });
  if (me.isLoading) return null;
  if (!RELEASERS.has(me.data?.role ?? "")) {
    return (
      <p className="mt-1 text-xs text-amber-800">
        Only a controller or a tenant admin can release a sales hold.
      </p>
    );
  }
  if (release.isSuccess) {
    return (
      <p role="status" className="mt-1 text-sm text-green-700">
        Released. Reminders to this customer may go on.
      </p>
    );
  }
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (comment.trim() !== "") release.mutate();
  };
  return (
    <form onSubmit={submit} className="mt-2 space-y-1">
      <label className="flex flex-col text-xs text-amber-900">
        Why it can be released (what the account owner said)
        <input
          value={comment}
          maxLength={500}
          onChange={(e) => {
            release.reset();
            setComment(e.target.value);
          }}
          className="rounded border border-amber-300 bg-white px-2 py-1 text-sm"
        />
      </label>
      <button
        type="submit"
        disabled={comment.trim() === "" || release.isPending}
        className="rounded bg-amber-700 px-3 py-1 text-xs text-white disabled:opacity-50"
      >
        {release.isPending ? "Releasing…" : "Release the hold"}
      </button>
      {release.error && (
        <p role="alert" className="text-xs text-red-700">
          {release.error.message}
        </p>
      )}
    </form>
  );
}

export function reasonLabel(code: string): string {
  return REASON_LABELS[code] ?? words(code);
}

function Emails() {
  const [opened, setOpened] = useState<string | null>(null);
  const pages = useInfiniteQuery({
    queryKey: ["inbox", "emails"],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/inbox/emails", {
          params: { query: { limit: PAGE, ...(pageParam ? { after: pageParam } : {}) } },
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_after ?? undefined,
  });
  const rows = pages.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-label="Emails for a person" className="space-y-2">
      <h2 className="text-base font-semibold text-slate-900">Emails</h2>
      <p className="text-xs text-slate-500">
        Every email the pipeline stopped on, and every email sorted as spam: nothing is hidden.
        Subjects are the sender&apos;s words (untrusted), shown as plain text.
      </p>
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
        <p className="text-sm text-slate-600">No email waits for a person.</p>
      )}
      <ul className="space-y-2">
        {rows.map((e) => (
          <li
            key={e.id}
            aria-label={`Email from ${e.from_email ?? "unknown"}`}
            className="rounded-lg bg-white p-3 text-sm ring-1 ring-slate-200"
          >
            <div className="flex flex-wrap items-baseline gap-2">
              <span
                data-testid="email-reason"
                className={`rounded px-2 py-0.5 text-xs ${e.reason === "spam" ? "bg-slate-200 text-slate-800" : "bg-amber-100 text-amber-900"}`}
              >
                {reasonLabel(e.reason)}
              </span>
              {e.reason_detail && (
                <span className="font-mono text-xs text-slate-500">{e.reason_detail}</span>
              )}
              <span className="ml-auto text-xs text-slate-500">{dateTime(e.received_at)}</span>
            </div>
            <p className="mt-1 font-mono text-xs text-slate-700">{e.from_email ?? "(unknown)"}</p>
            <p dir="auto" className="text-slate-900">
              {e.subject || "(no subject)"}
            </p>
            <p className="text-xs text-slate-500">
              {statusLabel(e.status)}
              {e.classification ? ` · class ${e.classification}` : ""}
              {e.language ? ` · ${e.language}` : ""} · {e.attachment_count} attachment(s)
              {e.task_id ? " · a task is open" : ""}
            </p>
            <p className="mt-1 text-slate-700">
              <span className="font-medium">What to do: </span>
              {e.what_to_do}
            </p>
            <div className="mt-2">
              {opened === e.id ? (
                <OriginalEmail key={e.id} emailId={e.id} />
              ) : (
                <button
                  className="text-xs text-slate-700 underline"
                  onClick={() => {
                    setOpened(e.id);
                  }}
                >
                  Show the original…
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
      {pages.hasNextPage && (
        <button
          className="rounded border border-slate-300 px-3 py-1 text-sm disabled:opacity-50"
          disabled={pages.isFetchingNextPage}
          onClick={() => {
            void pages.fetchNextPage();
          }}
        >
          {pages.isFetchingNextPage ? "Loading…" : "More emails"}
        </button>
      )}
    </section>
  );
}

function Tasks({ onOpenDispute }: { onOpenDispute: (id: string) => void }) {
  const pages = useInfiniteQuery({
    queryKey: ["inbox", "tasks"],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/inbox/tasks", {
          params: { query: { limit: PAGE, ...(pageParam ? { after: pageParam } : {}) } },
        }),
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_after ?? undefined,
  });
  const rows = pages.data?.pages.flatMap((p) => p.items) ?? [];

  return (
    <section aria-label="Open tasks" className="space-y-2">
      <h2 className="text-base font-semibold text-slate-900">Open tasks</h2>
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
      {pages.data && rows.length === 0 && <p className="text-sm text-slate-600">No open task.</p>}
      <ul className="space-y-2">
        {rows.map((t) => (
          <li key={t.id} className="rounded-lg bg-amber-50 p-3 text-sm">
            <div className="flex flex-wrap items-baseline gap-2">
              <span
                data-testid="task-reason"
                className="rounded bg-amber-200 px-2 py-0.5 text-xs text-amber-900"
              >
                {reasonLabel(t.reason)}
              </span>
              <span className="text-xs text-slate-500">
                {words(t.kind)}
                {t.assignee_role ? ` · for ${statusLabel(t.assignee_role)}` : ""}
                {t.invoice_number ? ` · ${t.invoice_number}` : ""}
              </span>
              <span className="ml-auto text-xs text-slate-500">{dateTime(t.created_at)}</span>
            </div>
            <p className="mt-1 font-medium text-amber-900">{t.title}</p>
            {t.reason_detail && <p className="text-xs text-amber-800">{t.reason_detail}</p>}
            <p className="text-amber-900">
              <span className="font-medium">What to do: </span>
              {t.what_to_do}
            </p>
            {t.links.sales_hold_id && <ReleaseHold holdId={t.links.sales_hold_id} />}
            {t.links.dispute_id && (
              <button
                className="mt-1 text-xs text-slate-700 underline"
                onClick={() => {
                  onOpenDispute(t.links.dispute_id ?? "");
                }}
              >
                Open dispute {t.links.dispute_ref ?? ""}
              </button>
            )}
          </li>
        ))}
      </ul>
      {pages.hasNextPage && (
        <button
          className="rounded border border-slate-300 px-3 py-1 text-sm disabled:opacity-50"
          disabled={pages.isFetchingNextPage}
          onClick={() => {
            void pages.fetchNextPage();
          }}
        >
          {pages.isFetchingNextPage ? "Loading…" : "More tasks"}
        </button>
      )}
    </section>
  );
}

/** "Needs a person" (3.9): what the pipeline left for a human, with what to do. */
export function InboxPage({ onOpenDispute }: { onOpenDispute: (id: string) => void }) {
  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold text-slate-900">Needs a person</h1>
      <div className="grid gap-6 lg:grid-cols-2">
        <Emails />
        <Tasks onOpenDispute={onOpenDispute} />
      </div>
    </div>
  );
}
