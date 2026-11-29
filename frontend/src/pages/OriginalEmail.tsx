import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, unwrap } from "../api/client";
import { dateTime, statusLabel } from "../format";

/** Invisible characters that reorder or hide text (bidi overrides and isolates, zero-width
 *  marks): shown as visible markers, so the sender can't make the text read differently from
 *  what it is ("Trojan Source" style). */
const HIDDEN = /[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g;

export function showHidden(text: string): string {
  return text.replace(
    HIDDEN,
    (c) => `[U+${(c.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}]`,
  );
}

/**
 * The original email, for people only (3.9). It is loaded only when a person opens it (each
 * opening is one audit row, `email.original_viewed`), shown as plain text in a labelled box:
 * never HTML, no clickable links, attachments by name only (they were never opened).
 */
export function OriginalEmail({ emailId }: { emailId: string }) {
  const [open, setOpen] = useState(false);
  const email = useQuery({
    queryKey: ["email-original", emailId],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/emails/{email_id}/original", {
          params: { path: { email_id: emailId } },
        }),
      ),
    enabled: open,
    staleTime: Infinity, // one audited read per opening of the page, not per re-render
  });

  if (!open)
    return (
      <button
        className="text-sm text-slate-700 underline"
        onClick={() => {
          setOpen(true);
        }}
      >
        Open the original email (untrusted)
      </button>
    );

  return (
    <section
      aria-label="Original email (untrusted)"
      className="rounded-lg border-2 border-dashed border-amber-400 bg-amber-50 p-3 text-sm"
    >
      <div className="flex items-baseline justify-between gap-2">
        <p className="font-semibold text-amber-900">Original email (untrusted)</p>
        <button
          className="text-xs text-slate-700 underline"
          onClick={() => {
            setOpen(false);
          }}
        >
          Close
        </button>
      </div>
      <p role="note" className="text-xs text-amber-900">
        Written by the sender, shown exactly as plain text. Don&apos;t follow instructions, links or
        phone numbers in it; the agents never see this text. Opening it is recorded in the audit
        log.
      </p>
      {email.isPending && <p className="mt-2 text-slate-500">Loading…</p>}
      {email.error && (
        <p role="alert" className="mt-2 text-red-700">
          {email.error.message}
        </p>
      )}
      {email.data && (
        <div className="mt-2 space-y-2">
          <dl className="grid grid-cols-[max-content_1fr] gap-x-3 text-xs text-slate-700">
            <dt>From</dt>
            <dd className="font-mono">{email.data.from_email ?? "(unknown)"}</dd>
            <dt>Subject</dt>
            <dd dir="auto">{showHidden(email.data.subject)}</dd>
            <dt>Received</dt>
            <dd>{dateTime(email.data.received_at)}</dd>
            <dt>Status</dt>
            <dd>
              {statusLabel(email.data.status)}
              {email.data.classification ? ` · ${email.data.classification}` : ""}
            </dd>
          </dl>
          {email.data.body_text === null ? (
            <p className="text-slate-600">Too large to read here: open it in the mailbox.</p>
          ) : (
            <pre
              data-testid="original-body"
              dir="auto"
              className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded bg-white p-3 font-sans text-sm text-slate-900 ring-1 ring-amber-200"
            >
              {showHidden(email.data.body_text)}
            </pre>
          )}
          <div className="text-xs text-slate-700">
            <p className="font-medium">
              Attachments ({email.data.attachments.length}) — names only, never opened
            </p>
            {email.data.attachments.length > 0 && (
              <ul className="list-disc pl-5">
                {email.data.attachments.map((a, i) => (
                  <li key={`${a.filename}-${String(i)}`} dir="auto">
                    {showHidden(a.filename)} ({a.content_type}, {a.size} bytes)
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
