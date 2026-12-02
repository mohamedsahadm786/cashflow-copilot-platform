import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, api, newIdempotencyKey, unwrap, type Schemas } from "../api/client";
import { dateTime, statusLabel } from "../format";
import { wordDiff } from "../wordDiff";

type Message = Schemas["MessageOut"];

const LANGUAGES: Record<string, string> = {
  en: "English",
  ar: "Arabic",
  bilingual: "English + Arabic",
};

/** Each paragraph gets its own direction, so an Arabic paragraph of a bilingual reply reads
 *  right to left and the English one left to right. */
export function Paragraphs({ text, testId }: { text: string; testId?: string }) {
  const parts = text.split(/\n\s*\n/);
  return (
    <div data-testid={testId} className="space-y-2">
      {parts.map((p, i) => (
        <p key={i} dir="auto" className="whitespace-pre-wrap">
          {p}
        </p>
      ))}
    </div>
  );
}

/** Demo 4 finding 4: what the editor changed, word by word (plain text: React text nodes,
 *  never HTML). Removed words are struck through in red, added ones underlined in green. */
export function EditDiff({
  before,
  after,
  label,
}: {
  before: string;
  after: string;
  label: string;
}) {
  const parts = wordDiff(before, after);
  return (
    <div aria-label={label} className="whitespace-pre-wrap" dir="auto">
      {parts.map((p, i) =>
        p.kind === "same" ? (
          <span key={i}>{p.text}</span>
        ) : p.kind === "added" ? (
          <ins key={i} data-testid="diff-added" className="bg-emerald-100 text-emerald-900">
            {p.text}
          </ins>
        ) : (
          <del key={i} data-testid="diff-removed" className="bg-red-100 text-red-800">
            {p.text}
          </del>
        ),
      )}
    </div>
  );
}

function problemText(e: Error): string {
  return e instanceof ApiError ? `${e.problem.title}. ${e.problem.detail ?? ""}` : e.message;
}

/**
 * The drafted reply of a dispute (3.7's template, never a model) and its decision: Approve /
 * Edit / Reject. Nothing is sent from a draft; the send happens last, after an approval, with
 * the allowlist and the daily caps checked again. The editor of a draft is its maker and
 * can't approve it: the API refuses (maker-checker); the screen says so before the click.
 */
export function ReplyPanel({
  message,
  disputeId,
  mayDecide,
  refreshKey,
  noun = "reply",
}: {
  message: Message;
  disputeId?: string;
  mayDecide: boolean;
  /** 4.1: the query to refresh after a decision (a collection case's detail). */
  refreshKey?: readonly unknown[];
  /** 4.1: "reminder" on a collection case; "reply" on a dispute. */
  noun?: string;
}) {
  const Noun = noun.charAt(0).toUpperCase() + noun.slice(1);
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [subject, setSubject] = useState(message.subject);
  const [body, setBody] = useState(message.body);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: refreshKey ?? ["dispute", disputeId] });
  };

  const decide = useMutation({
    mutationFn: async (action: "approve" | "reject") => {
      const path =
        action === "approve"
          ? ("/api/v1/outbound-messages/{message_id}/approve" as const)
          : ("/api/v1/outbound-messages/{message_id}/reject" as const);
      return unwrap(
        await api.POST(path, {
          params: {
            path: { message_id: message.id },
            header: { "Idempotency-Key": newIdempotencyKey() },
          },
          body: {},
        }),
      );
    },
    onSuccess: (d) => {
      setNote({
        ok: true,
        text:
          d.outcome === "approved"
            ? `${Noun} approved. It is sent next, after the allowlist and the daily caps are checked again.`
            : `${Noun} rejected: it will not be sent.`,
      });
      refresh();
    },
    onError: (e) => {
      setNote({ ok: false, text: problemText(e) });
    },
  });

  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/outbound-messages/{message_id}", {
          params: { path: { message_id: message.id } },
          body: { subject, body },
        }),
      ),
    onSuccess: () => {
      setEditing(false);
      setNote({
        ok: true,
        text: `Saved. You edited this ${noun}, so a different person must approve it.`,
      });
      refresh();
    },
    onError: (e) => {
      setNote({ ok: false, text: problemText(e) });
    },
  });

  const isDraft = message.status === "draft";
  const busy = decide.isPending || save.isPending;
  const blocked = message.approve_blocked_reason ?? null;
  // Demo 4 finding 3: the API refuses Reject too (an analyst on a final notice): say so.
  const rejectBlocked = message.reject_blocked_reason ?? null;
  const issues = message.edit_issues ?? [];
  const edited =
    message.original_body !== null &&
    message.original_body !== undefined &&
    message.original_subject !== null &&
    message.original_subject !== undefined
      ? { subject: message.original_subject, body: message.original_body }
      : null;
  const tooLong = subject.length > 300 || body.length > 20000;
  const empty = subject.trim() === "" || body.trim() === "";

  return (
    <section aria-label={Noun} className="space-y-3 rounded-lg bg-slate-50 p-4 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="font-medium text-slate-900">
          {Noun} to <span className="font-mono">{message.to_email}</span>
        </p>
        <span className="flex flex-wrap items-center gap-2">
          {message.edited_by_name && (
            // 3.10 (BUILD_LOG #046): a person changed the template's text, so a different
            // person must approve it; the approver must see that at a glance.
            <span
              data-testid="reply-edited-by"
              className="rounded bg-amber-100 px-2 py-0.5 text-xs font-semibold text-amber-900 ring-1 ring-amber-300"
            >
              Edited by {message.edited_by_name}
            </span>
          )}
          <span
            data-testid="reply-status"
            className="rounded bg-slate-200 px-2 py-0.5 text-xs text-slate-800"
          >
            {statusLabel(message.status)}
          </span>
        </span>
      </div>
      <p className="text-xs text-slate-500">
        {LANGUAGES[message.language] ?? message.language} · template {message.template}
        {message.approved_by_name ? ` · approved by ${message.approved_by_name}` : ""}
        {message.sent_at ? ` · sent ${dateTime(message.sent_at)}` : ""}
      </p>
      {message.status === "blocked" && (
        <p role="alert" className="rounded bg-red-50 px-3 py-2 text-red-700">
          Not sent: {message.blocked_reason ?? "blocked"}. A person must handle it (see Needs a
          person).
        </p>
      )}

      {edited && isDraft && !editing && (
        // Demo 4 finding 4: the approver sees exactly what the editor changed.
        <div
          data-testid="edit-diff"
          className="space-y-1 rounded bg-white p-3 text-xs ring-1 ring-amber-300"
        >
          <p className="font-semibold text-amber-900">
            What {message.edited_by_name ?? "the editor"} changed (the draft → the edit)
          </p>
          {edited.subject !== message.subject && (
            <EditDiff before={edited.subject} after={message.subject} label="Subject changes" />
          )}
          <EditDiff before={edited.body} after={message.body} label="Body changes" />
        </div>
      )}
      {issues.length > 0 && isDraft && (
        <div role="alert" className="rounded bg-red-50 px-3 py-2 text-red-700">
          <p className="font-medium">
            The edited text fails the checks every draft passes; it can&apos;t be approved:
          </p>
          <ul className="list-disc pl-5">
            {issues.map((i) => (
              <li key={`${i.code}:${i.detail}`}>{i.text}</li>
            ))}
          </ul>
        </div>
      )}

      {editing ? (
        <div className="space-y-2">
          <label className="block text-xs text-slate-600">
            Subject
            <input
              aria-label={`${Noun} subject`}
              dir="auto"
              className="mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-sm"
              value={subject}
              onChange={(e) => {
                setSubject(e.target.value);
              }}
            />
          </label>
          <label className="block text-xs text-slate-600">
            Body
            <textarea
              aria-label={`${Noun} body`}
              dir="auto"
              rows={10}
              className="mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-sm"
              value={body}
              onChange={(e) => {
                setBody(e.target.value);
              }}
            />
          </label>
          {tooLong && (
            <p className="text-xs text-red-700">
              At most 300 characters of subject, 20,000 of body.
            </p>
          )}
          <p className="text-xs text-slate-500">
            Saving makes you this {noun}&apos;s editor: a different person must approve it.
          </p>
          <div className="flex gap-2">
            <button
              disabled={busy || tooLong || empty}
              onClick={() => {
                save.mutate();
              }}
              className="rounded bg-slate-800 px-3 py-1.5 text-white disabled:opacity-50"
            >
              {save.isPending ? "Saving…" : "Save the edit"}
            </button>
            <button
              disabled={busy}
              onClick={() => {
                setEditing(false);
                setSubject(message.subject);
                setBody(message.body);
              }}
              className="rounded border border-slate-300 px-3 py-1.5 disabled:opacity-50"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="rounded bg-white p-3 ring-1 ring-slate-200">
          <p dir="auto" className="font-medium text-slate-900">
            {message.subject}
          </p>
          <div className="mt-2 text-slate-800">
            <Paragraphs text={message.body} testId="reply-body" />
          </div>
        </div>
      )}

      {isDraft && mayDecide && !editing && (
        <div className="space-y-2">
          <div className="flex gap-2">
            <button
              disabled={busy || blocked !== null}
              title={blocked ?? undefined}
              onClick={() => {
                decide.mutate("approve");
              }}
              className="rounded bg-emerald-700 px-3 py-1.5 font-medium text-white disabled:opacity-50"
            >
              {decide.isPending && decide.variables === "approve"
                ? "Approving…"
                : `Approve ${noun}`}
            </button>
            <button
              disabled={busy}
              onClick={() => {
                setNote(null);
                setSubject(message.subject);
                setBody(message.body);
                setEditing(true);
              }}
              className="rounded border border-slate-300 px-3 py-1.5 disabled:opacity-50"
            >
              Edit
            </button>
            <button
              disabled={busy || rejectBlocked !== null}
              title={rejectBlocked ?? undefined}
              onClick={() => {
                decide.mutate("reject");
              }}
              className="rounded border border-slate-300 px-3 py-1.5 disabled:opacity-50"
            >
              {decide.isPending && decide.variables === "reject" ? "Rejecting…" : `Reject ${noun}`}
            </button>
          </div>
          {blocked && (
            <p role="note" className="text-xs text-slate-500">
              {blocked}
            </p>
          )}
          {rejectBlocked && rejectBlocked !== blocked && (
            <p role="note" className="text-xs text-slate-500">
              {rejectBlocked}
            </p>
          )}
        </div>
      )}

      {note && (
        <p
          role="status"
          className={`rounded px-3 py-2 ${note.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-700"}`}
        >
          {note.text}
        </p>
      )}
    </section>
  );
}
