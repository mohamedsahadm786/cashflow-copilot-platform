import type { Schemas } from "../api/client";
import { words } from "../format";

type Evidence = Schemas["EvidenceOut"];

const KIND_LABELS: Record<string, string> = {
  clause: "Contract / policy clause",
  similar_case: "Similar past case",
  invoice_fact: "Invoice (our ERP record)",
  einvoice_status: "E-invoice status",
  group_exposure: "Customer group exposure",
};

export function evidenceDomId(handle: string): string {
  return `evidence-${handle}`;
}

function asText(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** A tool's structured fields: scalars as a list, lists of records (invoice lines, group
 *  members) as small tables. Our own records only: no email text ever reaches here. */
function Fields({ fields }: { fields: Record<string, unknown> }) {
  const entries = Object.entries(fields);
  const scalars = entries.filter(([, v]) => !Array.isArray(v));
  const tables = entries.filter(
    (e): e is [string, Record<string, unknown>[]] => Array.isArray(e[1]) && e[1].every(isRecord),
  );
  return (
    <div className="space-y-2">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-0.5 text-xs">
        {scalars.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-slate-500">{words(k)}</dt>
            <dd dir="auto" className="text-slate-900">
              {asText(v)}
            </dd>
          </div>
        ))}
      </dl>
      {tables.map(([k, rows]) => {
        const cols = Array.from(new Set(rows.flatMap((r) => Object.keys(r))));
        return (
          <table key={k} className="w-full text-xs">
            <caption className="text-left text-slate-500">{words(k)}</caption>
            <thead className="text-left text-slate-500">
              <tr>
                {cols.map((c) => (
                  <th key={c} className="pr-2 font-normal">
                    {words(c)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i} className="border-t border-slate-100">
                  {cols.map((c) => (
                    <td key={c} dir="auto" className="pr-2">
                      {asText(r[c])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        );
      })}
    </div>
  );
}

/** One piece of evidence the agent was shown, as a person checks it against its source. */
export function EvidenceCard({ e, highlighted }: { e: Evidence; highlighted: boolean }) {
  return (
    <article
      id={evidenceDomId(e.handle)}
      aria-label={`Evidence ${e.handle}`}
      data-highlighted={highlighted ? "true" : "false"}
      className={`scroll-mt-4 rounded-lg bg-white p-3 text-sm ring-1 transition ${
        highlighted ? "ring-4 ring-amber-400" : "ring-slate-200"
      }`}
    >
      <header className="flex items-baseline justify-between gap-2">
        <p className="font-medium text-slate-900">
          <span className="mr-2 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-xs text-white">
            {e.handle}
          </span>
          {KIND_LABELS[e.kind] ?? words(e.kind)}
        </p>
        <span className="text-xs text-slate-500">
          {e.cited ? "cited" : "not cited"}
          {e.score ? ` · score ${e.score}` : ""}
        </span>
      </header>
      {e.clause ? (
        <div className="mt-2 space-y-1">
          <p className="text-slate-900" dir="auto">
            {e.clause.document_title}
          </p>
          <p className="text-xs text-slate-600">
            §{e.clause.section_no}
            {e.clause.section_title ? ` ${e.clause.section_title}` : ""}
            {e.clause.page_start !== null
              ? e.clause.page_end !== null && e.clause.page_end !== e.clause.page_start
                ? ` · pages ${String(e.clause.page_start)}–${String(e.clause.page_end)}`
                : ` · page ${String(e.clause.page_start)}`
              : " · (this section is no longer in the document's index)"}
          </p>
          <blockquote
            data-testid={`clause-text-${e.handle}`}
            dir="auto"
            className="whitespace-pre-wrap border-l-4 border-slate-300 pl-3 text-slate-800"
          >
            {e.clause.text}
          </blockquote>
          <p className="text-xs text-slate-500">
            From the company&apos;s own documents (trusted), as the agent read it.
          </p>
        </div>
      ) : e.fields ? (
        <div className="mt-2">
          <p className="mb-1 font-mono text-xs text-slate-600">{e.ref}</p>
          <Fields fields={e.fields} />
        </div>
      ) : (
        <p className="mt-2 whitespace-pre-wrap text-slate-800" dir="auto">
          {e.excerpt}
        </p>
      )}
    </article>
  );
}
