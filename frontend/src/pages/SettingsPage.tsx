import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type SubmitEvent } from "react";

import { api, unwrap, type Schemas } from "../api/client";
import { money } from "../format";
import { useMe } from "./AppLayout";
import { BankAccountsPage } from "./BankAccountsPage";
import { AiAppsTab, ConnectionsTab, UsersTab } from "./SettingsAdmin";
import { DocumentsTab } from "./SettingsDocuments";

/** The tenant settings tab (phase 3.7b): approval limits, dual approval, email caps and the
 *  bank accounts. Tenant admins only. The API refuses every write to anyone else (403); hiding
 *  the screen here is only a convenience. Each save is one request, one transaction and one
 *  audit row on the server. The forms check the same ranges the API does, so a person sees
 *  the reason before saving; the server's answer is shown if it still refuses. */

export type SettingsTab =
  | "users"
  | "connections"
  | "limits"
  | "dual"
  | "caps"
  | "hold"
  | "dunning"
  | "matching"
  | "bank"
  | "mailbox"
  | "aiapps"
  | "documents";

export const SETTINGS_TABS: readonly SettingsTab[] = [
  "users",
  "connections",
  "limits",
  "dual",
  "caps",
  "hold",
  "dunning",
  "matching",
  "bank",
  "mailbox",
  "aiapps",
  "documents",
];

const TABS: { id: SettingsTab; label: string }[] = [
  // 6.6c: running the company yourself (ADR-043).
  { id: "users", label: "Users" },
  { id: "connections", label: "Connections" },
  { id: "limits", label: "Approval limits" },
  { id: "dual", label: "Dual approval" },
  { id: "caps", label: "Email caps" },
  { id: "hold", label: "Sales hold" },
  { id: "dunning", label: "Reminders" },
  // P2-17: how this company numbers its invoices (cash matching and the email reader use it).
  { id: "matching", label: "Matching" },
  { id: "bank", label: "Bank accounts" },
  { id: "mailbox", label: "Mailbox" },
  { id: "aiapps", label: "AI apps" },
  // P2-11: contracts and policies (every role sees them; controllers and admins upload).
  { id: "documents", label: "Documents" },
];
/** P2-11: the one tab every role gets (the rest of Settings is for tenant admins). */
const EVERYONE: readonly SettingsTab[] = ["documents"];

const ROLES = ["analyst", "controller", "tenant_admin"] as const;
const ROLE_LABELS: Record<(typeof ROLES)[number], string> = {
  analyst: "Analyst",
  controller: "Controller",
  tenant_admin: "Tenant admin",
};
const MONEY_ACTIONS = ["payment_allocation", "credit_note"] as const;
const ACTION_LABELS: Record<string, string> = {
  payment_allocation: "Payments",
  credit_note: "Credit notes",
  outbound_message: "Emails",
};
const MAX_AMOUNT = 100_000_000;

/** The ranges approved on 28 Nov 2026 (the API and the database hold them too). */
export function amountError(text: string): string | null {
  const t = text.trim().replaceAll(",", "");
  if (t === "") return null;
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return "Use a number with at most 2 decimals";
  const n = Number(t);
  if (n <= 0) return "Must be more than 0";
  if (n > MAX_AMOUNT) return "At most AED 100,000,000";
  return null;
}

function capError(text: string, max: number): string | null {
  if (!/^\d+$/.test(text.trim())) return `A whole number from 1 to ${max.toLocaleString("en")}`;
  const n = Number(text);
  return n < 1 || n > max ? `A whole number from 1 to ${max.toLocaleString("en")}` : null;
}

const clean = (text: string) => text.trim().replaceAll(",", "");

export function SettingsPage({ initialTab = "limits" }: { initialTab?: SettingsTab }) {
  const me = useMe();
  const [chosen, setTab] = useState<SettingsTab>(initialTab);

  if (me.isLoading) return <p className="text-sm text-slate-500">Loading…</p>;
  const admin = me.data?.role === "tenant_admin";
  const tabs = admin ? TABS : TABS.filter((t) => EVERYONE.includes(t.id));
  const tab = admin || EVERYONE.includes(chosen) ? chosen : "documents";
  return (
    <section aria-label="Settings" className="space-y-4">
      <h1 className="text-lg font-semibold text-slate-900">Settings</h1>
      <div role="tablist" className="flex gap-2 border-b border-slate-200">
        {tabs.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => {
              setTab(t.id);
            }}
            className={
              tab === t.id
                ? "border-b-2 border-slate-900 px-3 py-2 text-sm font-medium text-slate-900"
                : "px-3 py-2 text-sm text-slate-600 hover:text-slate-900"
            }
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "users" && <UsersTab />}
      {tab === "connections" && (
        <ConnectionsTab
          onMailbox={() => {
            setTab("mailbox");
          }}
        />
      )}
      {tab === "aiapps" && <AiAppsTab />}
      {tab === "limits" && <LimitsTab />}
      {tab === "dual" && <DualTab />}
      {tab === "caps" && <CapsTab />}
      {tab === "hold" && <HoldTab />}
      {tab === "dunning" && <DunningTab />}
      {tab === "matching" && <MatchingTab />}
      {tab === "bank" && <BankAccountsPage />}
      {tab === "mailbox" && <MailboxTab />}
      {tab === "documents" && <DocumentsTab />}
      {!admin && (
        <p className="text-xs text-slate-500">
          Users, connections, limits, dual approval, email caps, the sales hold, reminders,
          matching, bank accounts and AI apps are for tenant admins.
        </p>
      )}
    </section>
  );
}

const APPLIES_AT_DECISION = "It applies to the next decision, also on items already waiting.";

function Saved({ error, saved, note }: { error: Error | null; saved: boolean; note?: string }) {
  if (error) {
    return (
      <p role="alert" className="text-sm text-red-700">
        {error.message}
      </p>
    );
  }
  return saved ? (
    <p role="status" className="text-sm text-green-700">
      Saved. {note}
    </p>
  ) : null;
}

// ------------------------------------------------------------------ approval limits
type Cells = Record<string, string>; // "analyst:payment_allocation" → "25000.00" ("" = no right)
const cellKey = (role: string, action: string) => `${role}:${action}`;

function LimitsTab() {
  const limits = useQuery({
    queryKey: ["approval-limits"],
    queryFn: async () => unwrap(await api.GET("/api/v1/approval-limits")),
  });
  if (limits.error) return <Saved error={limits.error} saved={false} />;
  if (!limits.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return <LimitsForm current={limits.data} />;
}

function LimitsForm({ current }: { current: Schemas["ApprovalLimitsOut"] }) {
  const queryClient = useQueryClient();
  const [cells, setCells] = useState<Cells>(() => {
    const c: Cells = {};
    for (const l of current.limits) {
      c[cellKey(l.role, l.action_type)] = l.max_amount ?? "yes";
    }
    return c;
  });
  const [result, setResult] = useState<Schemas["ApprovalLimitsOut"]>(current);
  const errors = Object.fromEntries(
    Object.entries(cells)
      .filter(([k]) => !k.endsWith(":outbound_message"))
      .map(([k, v]) => [k, amountError(v)]),
  );
  const invalid = Object.values(errors).some((e) => e !== null);

  const save = useMutation({
    mutationFn: async () => {
      const rows: Schemas["LimitItem"][] = [];
      for (const role of ROLES) {
        for (const action of MONEY_ACTIONS) {
          const v = clean(cells[cellKey(role, action)] ?? "");
          if (v !== "") rows.push({ role, action_type: action, max_amount: v });
        }
        if (cells[cellKey(role, "outbound_message")] === "yes") {
          rows.push({ role, action_type: "outbound_message", max_amount: null });
        }
      }
      return unwrap(await api.PUT("/api/v1/approval-limits", { body: { limits: rows } }));
    },
    onSuccess: (data) => {
      setResult(data);
      void queryClient.invalidateQueries({ queryKey: ["approval-limits"] });
      void queryClient.invalidateQueries({ queryKey: ["me"] });
    },
  });
  const set = (key: string, value: string) => {
    save.reset();
    setCells((c) => ({ ...c, [key]: value }));
  };
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (!invalid) save.mutate();
  };

  return (
    <form onSubmit={submit} className="max-w-4xl space-y-3">
      <p className="text-sm text-slate-600">
        The most each role may approve, in AED. Empty = that role can't approve it. Above every
        limit, an item becomes a task to handle in the ERP.
      </p>
      {result.self_promotion && save.isSuccess && (
        <p role="alert" className="rounded bg-amber-50 p-2 text-sm text-amber-900">
          Warning: you gave your own role (tenant admin) an approval limit. The person who sets the
          limits can now also use them. This change is marked in the audit log.
        </p>
      )}
      {result.admin_can_approve && !(result.self_promotion && save.isSuccess) && (
        <p className="rounded bg-amber-50 p-2 text-sm text-amber-900">
          Tenant admins can approve items (their role has a limit).
        </p>
      )}
      <div className="overflow-x-auto rounded-lg bg-white ring-1 ring-slate-200">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500">
            <tr>
              <th className="px-3 py-2">Role</th>
              {[...MONEY_ACTIONS, "outbound_message"].map((a) => (
                <th key={a} className="px-3 py-2">
                  {ACTION_LABELS[a]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROLES.map((role) => (
              <tr key={role} className="border-t border-slate-100 align-top">
                <td className="px-3 py-2 font-medium">{ROLE_LABELS[role]}</td>
                {MONEY_ACTIONS.map((action) => {
                  const key = cellKey(role, action);
                  const label = `${ROLE_LABELS[role]} ${ACTION_LABELS[action] ?? action} limit`;
                  return (
                    <td key={action} className="px-3 py-2">
                      <input
                        aria-label={label}
                        value={cells[key] ?? ""}
                        inputMode="decimal"
                        placeholder="can't approve"
                        onChange={(e) => {
                          set(key, e.target.value);
                        }}
                        className="w-36 rounded border border-slate-300 px-2 py-1 font-mono"
                      />
                      {errors[key] && <p className="text-xs text-red-700">{errors[key]}</p>}
                    </td>
                  );
                })}
                <td className="px-3 py-2">
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={cells[cellKey(role, "outbound_message")] === "yes"}
                      onChange={(e) => {
                        set(cellKey(role, "outbound_message"), e.target.checked ? "yes" : "");
                      }}
                    />
                    {`${ROLE_LABELS[role]} may approve emails`}
                  </label>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-slate-500">Viewers can never approve anything.</p>
      <button
        type="submit"
        disabled={invalid || save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {save.isPending ? "Saving…" : "Save limits"}
      </button>
      <Saved error={save.error} saved={save.isSuccess} note={APPLIES_AT_DECISION} />
    </form>
  );
}

// ------------------------------------------------------------------ dual approval
function DualTab() {
  const rules = useQuery({
    queryKey: ["dual-approval"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/dual-approval")),
  });
  if (rules.error) return <Saved error={rules.error} saved={false} />;
  if (!rules.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return <DualForm current={rules.data} />;
}

function DualForm({ current }: { current: Schemas["DualApprovalOut"] }) {
  const queryClient = useQueryClient();
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(current.rules.map((r) => [r.action_type, r.above_amount])),
  );
  const [strict, setStrict] = useState(current.strict);
  const errors = Object.fromEntries(MONEY_ACTIONS.map((a) => [a, amountError(values[a] ?? "")]));
  const invalid = Object.values(errors).some((e) => e !== null);
  const save = useMutation({
    mutationFn: async () => {
      const rules = MONEY_ACTIONS.filter((a) => clean(values[a] ?? "") !== "").map((a) => ({
        action_type: a,
        above_amount: clean(values[a] ?? ""),
      }));
      return unwrap(await api.PUT("/api/v1/settings/dual-approval", { body: { rules, strict } }));
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["dual-approval"] });
    },
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (!invalid) save.mutate();
  };

  return (
    <form onSubmit={submit} className="max-w-2xl space-y-3">
      <p className="text-sm text-slate-600">
        Above this amount, two different people must approve, whatever the first one&apos;s limit
        (&quot;four eyes&quot;). The second must be within their own limit. Empty = off: one
        approval within a limit is enough.
      </p>
      <div>
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input
            type="checkbox"
            checked={strict}
            onChange={(e) => {
              save.reset();
              setStrict(e.target.checked);
            }}
          />
          Both approvers must be within their own limit (strict)
        </label>
        <p className="text-xs text-slate-500">
          {strict
            ? "On: above the amount, someone whose limit doesn't cover it can't give the first approval either."
            : "Off: above the amount, someone over their limit may give the first approval; a higher limit finishes it."}
        </p>
      </div>
      {MONEY_ACTIONS.map((a) => {
        const label = `${ACTION_LABELS[a] ?? a} above (AED)`;
        const v = clean(values[a] ?? "");
        return (
          <div key={a}>
            <label className="flex flex-col text-sm text-slate-700">
              {label}
              <input
                value={values[a] ?? ""}
                inputMode="decimal"
                placeholder="off"
                onChange={(e) => {
                  save.reset();
                  setValues((old) => ({ ...old, [a]: e.target.value }));
                }}
                className="w-48 rounded border border-slate-300 px-2 py-1 font-mono"
              />
            </label>
            {errors[a] ? (
              <p className="text-xs text-red-700">{errors[a]}</p>
            ) : (
              <p className="text-xs text-slate-500">
                {v === "" ? "Off" : `Two people above ${money(v)}`}
              </p>
            )}
          </div>
        );
      })}
      <button
        type="submit"
        disabled={invalid || save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {save.isPending ? "Saving…" : "Save dual approval"}
      </button>
      <Saved error={save.error} saved={save.isSuccess} note={APPLIES_AT_DECISION} />
    </form>
  );
}

// ------------------------------------------------------------------ email caps
function CapsTab() {
  const caps = useQuery({
    queryKey: ["email-caps"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/email-caps")),
  });
  if (caps.error) return <Saved error={caps.error} saved={false} />;
  if (!caps.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return <CapsForm current={caps.data} />;
}

function CapsForm({ current }: { current: Schemas["EmailCaps"] }) {
  const queryClient = useQueryClient();
  const [contact, setContact] = useState(String(current.daily_contact_email_cap));
  const [total, setTotal] = useState(String(current.daily_email_cap));
  const contactError = capError(contact, 10);
  const totalError = capError(total, 5000);
  const invalid = contactError !== null || totalError !== null;
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT("/api/v1/settings/email-caps", {
          body: { daily_contact_email_cap: Number(contact), daily_email_cap: Number(total) },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["email-caps"] });
    },
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (!invalid) save.mutate();
  };
  const field = (
    label: string,
    value: string,
    setValue: (v: string) => void,
    error: string | null,
  ) => (
    <div>
      <label className="flex flex-col text-sm text-slate-700">
        {label}
        <input
          value={value}
          inputMode="numeric"
          onChange={(e) => {
            save.reset();
            setValue(e.target.value);
          }}
          className="w-32 rounded border border-slate-300 px-2 py-1 font-mono"
        />
      </label>
      {error && <p className="text-xs text-red-700">{error}</p>}
    </div>
  );

  return (
    <form onSubmit={submit} className="max-w-2xl space-y-3">
      <p className="text-sm text-slate-600">
        The most emails sent per day (in the company&apos;s time zone). An approved email over a cap
        is blocked, not sent, and shows up as a task.
      </p>
      {field("Emails to one contact per day (1–10)", contact, setContact, contactError)}
      {field("Emails for the whole company per day (1–5,000)", total, setTotal, totalError)}
      <button
        type="submit"
        disabled={invalid || save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {save.isPending ? "Saving…" : "Save email caps"}
      </button>
      <Saved
        error={save.error}
        saved={save.isSuccess}
        note="The next email is counted against them."
      />
    </form>
  );
}

// ------------------------------------------------------------------ sales hold (4.0)
/** Whole days 1-365 (the API and the database hold the same range). */
export function windowError(text: string): string | null {
  if (!/^\d+$/.test(text.trim())) return "A whole number of days from 1 to 365";
  const n = Number(text);
  return n < 1 || n > 365 ? "A whole number of days from 1 to 365" : null;
}

function HoldTab() {
  const hold = useQuery({
    queryKey: ["sales-hold-settings"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/sales-hold")),
  });
  if (hold.error) return <Saved error={hold.error} saved={false} />;
  if (!hold.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return <HoldForm current={hold.data} />;
}

function HoldForm({ current }: { current: Schemas["SalesHoldSettingsOut"] }) {
  const queryClient = useQueryClient();
  const [amount, setAmount] = useState(current.min_amount);
  const [days, setDays] = useState(String(current.window_days));
  const amountProblem = clean(amount) === "" ? "Required" : amountError(amount);
  const daysProblem = windowError(days);
  const invalid = amountProblem !== null || daysProblem !== null;
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT("/api/v1/settings/sales-hold", {
          body: { min_amount: clean(amount), window_days: Number(days) },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["sales-hold-settings"] });
    },
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (!invalid) save.mutate();
  };
  return (
    <form onSubmit={submit} className="max-w-2xl space-y-3">
      <p className="text-sm text-slate-600">
        With a CRM connected, an open deal of at least this amount (AED) that closes within this
        many days pauses reminders to the customer until a controller or admin releases the hold.
        Deals in another currency get a task instead. No CRM: nothing changes.
      </p>
      <div>
        <label className="flex flex-col text-sm text-slate-700">
          Minimum deal (AED)
          <input
            value={amount}
            inputMode="decimal"
            onChange={(e) => {
              save.reset();
              setAmount(e.target.value);
            }}
            className="w-48 rounded border border-slate-300 px-2 py-1 font-mono"
          />
        </label>
        {amountProblem ? (
          <p className="text-xs text-red-700">{amountProblem}</p>
        ) : (
          <p className="text-xs text-slate-500">{`Deals of ${money(clean(amount))} or more`}</p>
        )}
      </div>
      <div>
        <label className="flex flex-col text-sm text-slate-700">
          Closing within (days, 1–365)
          <input
            value={days}
            inputMode="numeric"
            onChange={(e) => {
              save.reset();
              setDays(e.target.value);
            }}
            className="w-32 rounded border border-slate-300 px-2 py-1 font-mono"
          />
        </label>
        {daysProblem && <p className="text-xs text-red-700">{daysProblem}</p>}
      </div>
      <button
        type="submit"
        disabled={invalid || save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {save.isPending ? "Saving…" : "Save sales hold"}
      </button>
      <Saved
        error={save.error}
        saved={save.isSuccess}
        note="It applies at the next check (after the next CRM sync, or the daily review)."
      />
    </form>
  );
}

// ------------------------------------------------------------------ reminder cadence (4.1)
const DUNNING_FIELDS = [
  ["friendly_day", "Friendly reminder (step 1)"],
  ["firm_day", "Firm reminder (step 2)"],
  ["final_day", "Final notice (step 3, a controller approves)"],
  ["stop_day", "Stop reminders and call the customer"],
] as const;
type DunningDays = Record<(typeof DUNNING_FIELDS)[number][0], string>;

/** Whole days 1-120 after the due date, strictly increasing (the API and the database hold
 *  the same rule). One message for the whole form, null when it is valid. */
export function dunningError(days: DunningDays): string | null {
  const values = DUNNING_FIELDS.map(([k]) => days[k].trim());
  if (values.some((v) => !/^\d+$/.test(v) || Number(v) < 1 || Number(v) > 120)) {
    return "Each day must be a whole number from 1 to 120";
  }
  const n = values.map(Number);
  return n.every((v, i) => i === 0 || v > (n[i - 1] ?? 0))
    ? null
    : "The days must be strictly increasing: friendly < firm < final notice < stop";
}

function DunningTab() {
  const current = useQuery({
    queryKey: ["dunning-settings"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/dunning")),
  });
  if (current.error) return <Saved error={current.error} saved={false} />;
  if (!current.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return <DunningForm current={current.data} />;
}

function DunningForm({ current }: { current: Schemas["DunningSettings"] }) {
  const queryClient = useQueryClient();
  const [days, setDays] = useState<DunningDays>({
    friendly_day: String(current.friendly_day),
    firm_day: String(current.firm_day),
    final_day: String(current.final_day),
    stop_day: String(current.stop_day),
  });
  const [preDue, setPreDue] = useState(current.pre_due);
  const problem = dunningError(days);
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT("/api/v1/settings/dunning", {
          body: {
            friendly_day: Number(days.friendly_day),
            firm_day: Number(days.firm_day),
            final_day: Number(days.final_day),
            stop_day: Number(days.stop_day),
            pre_due: preDue,
          },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["dunning-settings"] });
    },
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (problem === null) save.mutate();
  };
  return (
    <form onSubmit={submit} className="max-w-2xl space-y-3">
      <p className="text-sm text-slate-600">
        Days after the invoice&apos;s due date (UAE dates). Every reminder is drafted for a person
        to approve; at most one reminder per invoice every 7 days.
      </p>
      {DUNNING_FIELDS.map(([k, label]) => (
        <label key={k} className="flex items-center justify-between gap-3 text-sm text-slate-700">
          {label}
          <input
            aria-label={label}
            value={days[k]}
            inputMode="numeric"
            onChange={(e) => {
              save.reset();
              setDays({ ...days, [k]: e.target.value });
            }}
            className="w-20 rounded border border-slate-300 px-2 py-1 font-mono"
          />
        </label>
      ))}
      <label className="flex items-center gap-2 text-sm text-slate-700">
        <input
          type="checkbox"
          checked={preDue}
          onChange={(e) => {
            save.reset();
            setPreDue(e.target.checked);
          }}
        />
        Also a friendly reminder 3 days before the due date
      </label>
      {problem && <p className="text-xs text-red-700">{problem}</p>}
      <button
        type="submit"
        disabled={problem !== null || save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {save.isPending ? "Saving…" : "Save reminders"}
      </button>
      <Saved
        error={save.error}
        saved={save.isSuccess}
        note="Each case uses it at its next check."
      />
    </form>
  );
}

// ------------------------------------------------------------------ matching (P2-17)
const FORMAT_SOURCES: Record<string, string> = {
  erp: "from your ERP",
  admin: "set by an admin",
  default: "default",
};

/** The checks the API makes that a browser can make too (the API has the final word: a
 *  lookaround or backreference is refused there with its reason). */
export function formatError(text: string): string | null {
  const t = text.trim();
  if (t === "") return "Required";
  if (t.length > 100) return "At most 100 characters";
  try {
    new RegExp(t);
  } catch {
    return "Not a valid pattern";
  }
  return null;
}

function MatchingTab() {
  const format = useQuery({
    queryKey: ["invoice-number-format"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/invoice-numbers")),
  });
  if (format.error) return <Saved error={format.error} saved={false} />;
  if (!format.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return <FormatForm current={format.data} />;
}

function FormatForm({ current }: { current: Schemas["InvoiceNumberFormatOut"] }) {
  const queryClient = useQueryClient();
  const [pattern, setPattern] = useState(current.pattern);
  const problem = formatError(pattern);
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT("/api/v1/settings/invoice-numbers", { body: { pattern: pattern.trim() } }),
      ),
    onSuccess: (saved) => {
      queryClient.setQueryData(["invoice-number-format"], saved);
    },
  });
  const shown = save.data ?? current;
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (problem === null) save.mutate();
  };
  return (
    <form onSubmit={submit} className="max-w-2xl space-y-3">
      <p className="text-sm text-slate-600">
        How your invoice numbers are written. Cash matching looks for them in bank references, and
        the email reader in customers&apos; emails. A connected ERP sets it from your own invoices
        the first time it syncs; once you set it here, a sync never changes it.
      </p>
      <div>
        <label className="flex flex-col text-sm text-slate-700">
          Invoice number format
          <input
            value={pattern}
            spellCheck={false}
            onChange={(e) => {
              save.reset();
              setPattern(e.target.value);
            }}
            className="w-80 rounded border border-slate-300 px-2 py-1 font-mono"
          />
        </label>
        {problem ? (
          <p className="text-xs text-red-700">{problem}</p>
        ) : (
          <p className="text-xs text-slate-500">
            {"Digits are written \\d{n}: INV/\\d{4}/\\d{5} fits INV/2026/00001."}
          </p>
        )}
      </div>
      <p className="text-sm text-slate-700" data-testid="format-source">
        Source: {FORMAT_SOURCES[shown.source] ?? shown.source}
      </p>
      {shown.examples.length > 0 ? (
        <p className="text-sm text-slate-700">
          Your invoices that fit it:{" "}
          <span className="font-mono" data-testid="format-examples">
            {shown.examples.join(", ")}
          </span>
        </p>
      ) : (
        <p className="text-sm text-amber-700">None of your synced invoices fit this format yet.</p>
      )}
      <button
        type="submit"
        disabled={problem !== null || save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {save.isPending ? "Saving…" : "Save format"}
      </button>
      <Saved
        error={save.error}
        saved={save.isSuccess}
        note="It applies to the next bank line and email read."
      />
    </form>
  );
}

// ------------------------------------------------------------------ mailbox (6.6)
/** What Google's redirect back to /settings?gmail=… means (the API's callback sets it). */
export function gmailResult(search: string): { ok: boolean; text: string } | null {
  const q = new URLSearchParams(search);
  const result = q.get("gmail");
  if (result === null) return null;
  if (result === "connected" || result === "reconnected") {
    const send =
      q.get("send") === "yes"
        ? "It reads new mail and sends approved replies."
        : "It reads new mail only: sending was not allowed, so approved replies wait for a person.";
    const schedules =
      q.get("schedules") === "ok" ? "" : " Its sync starts at the next schedules run.";
    return { ok: true, text: `Mailbox ${result}. ${send}${schedules}` };
  }
  const why: Record<string, string> = {
    expired: "The sign-in took too long or was not started here. Start again.",
    cancelled: "Google's consent was cancelled. Nothing was connected.",
    failed: "That answer did not belong to this sign-in. Nothing was connected.",
    refused:
      q.get("reason") === "wrong_account"
        ? "You signed in to Google with another account. Sign in as the mailbox itself."
        : `Google's answer was refused (${q.get("reason") ?? "google"}). Nothing was connected.`,
  };
  return { ok: false, text: why[result] ?? "The mailbox was not connected." };
}

function MailboxTab() {
  const mailboxes = useQuery({
    queryKey: ["gmail-mailboxes"],
    queryFn: async () => unwrap(await api.GET("/api/v1/connections/gmail")),
  });
  const result = gmailResult(globalThis.location.search);
  if (mailboxes.error) return <Saved error={mailboxes.error} saved={false} />;
  if (!mailboxes.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return (
    <div className="max-w-2xl space-y-4">
      {result && (
        <p
          role={result.ok ? "status" : "alert"}
          className={result.ok ? "text-sm text-green-700" : "text-sm text-red-700"}
        >
          {result.text}
        </p>
      )}
      <MailboxList rows={mailboxes.data.mailboxes} />
      <ConnectGmail current={mailboxes.data} />
    </div>
  );
}

function MailboxList({ rows }: { rows: Schemas["MailboxRow"][] }) {
  if (rows.length === 0) return <p className="text-sm text-slate-600">No mailbox is connected.</p>;
  return (
    <table className="text-sm">
      <thead>
        <tr className="text-left text-slate-500">
          <th className="pr-4">Mailbox</th>
          <th className="pr-4">Status</th>
          <th className="pr-4">Sends replies</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.mailbox}>
            <td className="pr-4 font-mono">
              {r.mailbox}
              {!r.real && " (demo)"}
            </td>
            <td className="pr-4">
              {r.status}
              {r.last_error ? `: ${r.last_error}` : ""}
            </td>
            <td className="pr-4">{r.can_send ? "yes" : "no"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ConnectGmail({ current }: { current: Schemas["MailboxesOut"] }) {
  const [mailbox, setMailbox] = useState("");
  // P1-04 (19 Dec live test): the Pub/Sub topic and the OAuth redirect address are our
  // plumbing, the same for every company. When the platform has a topic configured, the form
  // shows neither and sends no topic (the server uses its own); only a setup without one
  // (a developer's laptop) asks for them.
  const platformManaged = Boolean(current.default_topic);
  const [topic, setTopic] = useState("");
  const start = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/connections/gmail/start", {
          body: { mailbox: mailbox.trim(), topic: platformManaged ? null : topic.trim() || null },
        }),
      ),
    onSuccess: (answer) => {
      // A top-level navigation to Google: it comes back to /settings?gmail=… (the API's callback).
      globalThis.location.assign(answer.authorization_url);
    },
  });
  if (!current.available) {
    return (
      <p className="text-sm text-slate-600">
        Gmail can&apos;t be connected here: the app has no Google OAuth client configured.
      </p>
    );
  }
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (mailbox.includes("@")) start.mutate();
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-slate-600">
        Connect your accounts-receivable inbox (the address customers write to). Google asks the
        inbox&apos;s owner to allow reading mail and sending the replies you approve. Only mail that
        arrives after this is read.
        {!platformManaged && (
          <>
            {" "}
            Google must list this redirect address for the OAuth client:{" "}
            <span className="font-mono">{current.redirect_uri}</span>
          </>
        )}
      </p>
      <label className="flex flex-col text-sm text-slate-700">
        Mailbox address
        <input
          value={mailbox}
          onChange={(e) => {
            start.reset();
            setMailbox(e.target.value);
          }}
          placeholder="ar@your-company.com"
          className="w-80 rounded border border-slate-300 px-2 py-1 font-mono"
        />
      </label>
      {!platformManaged && (
        <label className="flex flex-col text-sm text-slate-700">
          Pub/Sub topic
          <input
            value={topic}
            onChange={(e) => {
              start.reset();
              setTopic(e.target.value);
            }}
            placeholder="projects/<project-id>/topics/<name>"
            className="w-96 rounded border border-slate-300 px-2 py-1 font-mono"
          />
        </label>
      )}
      <button
        type="submit"
        disabled={!mailbox.includes("@") || start.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {start.isPending ? "Opening Google…" : "Connect with Google"}
      </button>
      <Saved error={start.error} saved={false} />
    </form>
  );
}
