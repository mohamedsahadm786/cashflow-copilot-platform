import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode, type SubmitEvent } from "react";

import { ApiError, api, unwrap, type Schemas } from "../api/client";
import { statusLabel } from "../format";
import { InviteResult } from "./PlatformPage";

/**
 * Settings tabs for running the company yourself (6.6c, ADR-043): Users, Connections and AI
 * apps. Tenant admins only; the API refuses everyone else (403) and holds every rule
 * (the last-admin guard, the SSRF guard, the secrets never coming back).
 */

const field = "rounded border border-slate-300 px-2 py-1";
const button = "rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50";
const quiet = "rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100";

function problemText(error: unknown): string {
  if (error instanceof ApiError) return error.problem.detail ?? error.problem.title;
  return "Can't reach the server";
}

function Alert({ error }: { error: unknown }) {
  if (!error) return null;
  return (
    <p role="alert" className="text-sm text-red-700">
      {problemText(error)}
    </p>
  );
}

const STATUS_WORDS: Record<string, string> = {
  active: "Active",
  invited: "Invited",
  invite_expired: "Invitation expired",
  deactivated: "Deactivated",
  locked: "Locked (too many failed sign-ins)",
};

/** What "Send reset link" did (6.6d). The link is never shown: only its owner may use it. */
export function ResetResult({ email, mail_sent, kind }: Schemas["ResetSent"] & { email: string }) {
  if (!mail_sent) {
    return (
      <p role="alert" className="text-sm text-red-700">
        No e-mail could be sent to {email}. Check the platform&apos;s e-mail sender, or ask them to
        use &quot;Forgot password?&quot; on the sign-in page later.
      </p>
    );
  }
  return (
    <p role="status" className="text-sm text-green-800">
      {kind === "sso_only"
        ? `${email} signs in with the company's Microsoft or Google account: they were e-mailed how to sign in (no password to reset).`
        : `A reset link was e-mailed to ${email}. It works once, for 30 minutes.`}
    </p>
  );
}

// ------------------------------------------------------------------ users
export function UsersTab() {
  const queryClient = useQueryClient();
  const users = useQuery({
    queryKey: ["users"],
    queryFn: async () => unwrap(await api.GET("/api/v1/users")),
  });
  const [lastInvite, setLastInvite] = useState<Schemas["InviteOut"] | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["users"] });
    void queryClient.invalidateQueries({ queryKey: ["checklist"] });
  };
  const act = useMutation({
    mutationFn: async (a: { kind: "resend" | "revoke" | "patch"; id: string; body?: object }) => {
      if (a.kind === "resend") {
        return unwrap(
          await api.POST("/api/v1/users/{user_id}/resend-invite", {
            params: { path: { user_id: a.id } },
          }),
        );
      }
      if (a.kind === "revoke") {
        unwrap(
          await api.POST("/api/v1/users/{user_id}/revoke-invite", {
            params: { path: { user_id: a.id } },
          }),
        );
        return null;
      }
      unwrap(
        await api.PATCH("/api/v1/users/{user_id}", {
          params: { path: { user_id: a.id } },
          body: a.body as Schemas["UserPatch"],
        }),
      );
      return null;
    },
    onSuccess: (invite) => {
      if (invite) setLastInvite(invite);
      refresh();
    },
  });
  // 6.6d: e-mail a reset link (the link itself never comes back to the admin).
  const reset = useMutation({
    mutationFn: async (u: { id: string; email: string }) => ({
      email: u.email,
      ...unwrap(
        await api.POST("/api/v1/users/{user_id}/send-reset-link", {
          params: { path: { user_id: u.id } },
        }),
      ),
    }),
  });
  if (users.error) return <Alert error={users.error} />;
  if (!users.data) return <p className="text-sm text-slate-500">Loading…</p>;
  const roles = users.data.roles;
  return (
    <div className="max-w-4xl space-y-4">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-slate-500">
            <th className="pr-3">Person</th>
            <th className="pr-3">Role</th>
            <th className="pr-3">Status</th>
            <th className="pr-3">Last sign-in</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {users.data.users.map((u) => (
            <tr key={u.user_id} className="border-t border-slate-100">
              <td className="py-1 pr-3">
                {u.display_name}
                <div className="font-mono text-xs text-slate-500">{u.email}</div>
              </td>
              <td className="pr-3">
                <select
                  aria-label={`Role of ${u.email}`}
                  value={u.role}
                  disabled={act.isPending}
                  onChange={(e) => {
                    act.mutate({ kind: "patch", id: u.user_id, body: { role: e.target.value } });
                  }}
                  className={field}
                >
                  {roles.map((r) => (
                    <option key={r} value={r}>
                      {statusLabel(r)}
                    </option>
                  ))}
                </select>
              </td>
              <td className="pr-3">{STATUS_WORDS[u.status] ?? u.status}</td>
              <td className="pr-3">{u.last_login_at ? u.last_login_at.slice(0, 10) : "—"}</td>
              <td className="flex gap-1 py-1">
                {(u.status === "active" || u.status === "locked") && !u.is_me && (
                  <button
                    className={quiet}
                    disabled={reset.isPending}
                    onClick={() => {
                      reset.mutate({ id: u.user_id, email: u.email });
                    }}
                  >
                    Send reset link
                  </button>
                )}
                {(u.status === "invited" || u.status === "invite_expired") && (
                  <>
                    <button
                      className={quiet}
                      onClick={() => {
                        act.mutate({ kind: "resend", id: u.user_id });
                      }}
                    >
                      Resend invitation
                    </button>
                    {u.status === "invited" && (
                      <button
                        className={quiet}
                        onClick={() => {
                          act.mutate({ kind: "revoke", id: u.user_id });
                        }}
                      >
                        Withdraw
                      </button>
                    )}
                  </>
                )}
                {u.status === "deactivated" || u.status === "locked" ? (
                  <button
                    className={quiet}
                    onClick={() => {
                      act.mutate({ kind: "patch", id: u.user_id, body: { is_active: true } });
                    }}
                  >
                    {u.status === "locked" ? "Unlock" : "Reactivate"}
                  </button>
                ) : (
                  u.status === "active" && (
                    <button
                      className={quiet}
                      onClick={() => {
                        act.mutate({ kind: "patch", id: u.user_id, body: { is_active: false } });
                      }}
                    >
                      Deactivate
                    </button>
                  )
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <Alert error={act.error} />
      <Alert error={reset.error} />
      {reset.data && <ResetResult {...reset.data} />}
      {lastInvite && <InviteResult invite={lastInvite} />}
      <InviteForm
        roles={roles}
        onInvited={(invite) => {
          setLastInvite(invite);
          refresh();
        }}
      />
      <p className="text-xs text-slate-500">
        A role change or a deactivation signs the person out at once (and ends their AI-app access).
        The company always keeps at least one tenant admin.
      </p>
    </div>
  );
}

function InviteForm({
  roles,
  onInvited,
}: {
  roles: string[];
  onInvited: (invite: Schemas["InviteOut"]) => void;
}) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState("analyst");
  const invite = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/users/invite", {
          body: {
            email: email.trim(),
            role: role as Schemas["Role"],
            display_name: name.trim() || null,
          },
        }),
      ),
    onSuccess: (r) => {
      setEmail("");
      setName("");
      onInvited(r);
    },
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (email.includes("@")) invite.mutate();
  };
  return (
    <form onSubmit={submit} aria-label="Invite someone" className="flex flex-wrap items-end gap-2">
      <label className="flex flex-col text-sm text-slate-700">
        E-mail
        <input
          aria-label="Invite e-mail"
          value={email}
          onChange={(e) => {
            invite.reset();
            setEmail(e.target.value);
          }}
          className={`${field} w-64 font-mono`}
        />
      </label>
      <label className="flex flex-col text-sm text-slate-700">
        Name (optional)
        <input
          aria-label="Invite name"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
          }}
          className={field}
        />
      </label>
      <label className="flex flex-col text-sm text-slate-700">
        Role
        <select
          aria-label="Invite role"
          value={role}
          onChange={(e) => {
            setRole(e.target.value);
          }}
          className={field}
        >
          {roles.map((r) => (
            <option key={r} value={r}>
              {statusLabel(r)}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" disabled={!email.includes("@") || invite.isPending} className={button}>
        {invite.isPending ? "Inviting…" : "Invite"}
      </button>
      <div className="w-full">
        <Alert error={invite.error} />
      </div>
    </form>
  );
}

// ------------------------------------------------------------------ connections
export function ConnectionsTab({ onMailbox }: { onMailbox: () => void }) {
  const list = useQuery({
    queryKey: ["connections"],
    queryFn: async () => unwrap(await api.GET("/api/v1/connections")),
  });
  if (list.error) return <Alert error={list.error} />;
  if (!list.data) return <p className="text-sm text-slate-500">Loading…</p>;
  const rows = list.data.connections;
  const odoo = rows.find((r) => r.kind === "odoo" && r.status !== "disabled");
  const sf = rows.find((r) => r.kind === "salesforce" && r.status !== "disabled");
  const mail = rows.filter(
    (r) => (r.kind === "gmail" || r.kind === "m365") && r.status !== "disabled",
  );
  return (
    <div className="max-w-3xl space-y-8">
      <Section title="ERP: Odoo">
        {odoo && <Current row={odoo} />}
        <OdooForm httpAllowed={list.data.odoo_http_allowed} connected={odoo !== undefined} />
      </Section>
      <Section title="CRM: Salesforce (optional)">
        {sf && <Current row={sf} />}
        <SalesforceForm connected={sf !== undefined} />
      </Section>
      <Section title="Single sign-on">
        <SsoForm />
      </Section>
      <Section title="Mailbox">
        <p className="text-sm text-slate-600">
          {mail.length > 0
            ? `Connected: ${mail.map((m) => m.connected_as ?? m.display_name).join(", ")}.`
            : "No mailbox is connected."}{" "}
          <button className="underline" onClick={onMailbox}>
            Open the Mailbox tab
          </button>
        </p>
      </Section>
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="space-y-3">
      <h2 className="text-base font-semibold text-slate-900">{title}</h2>
      {children}
    </section>
  );
}

function Current({ row }: { row: Schemas["ConnectionRow"] }) {
  const queryClient = useQueryClient();
  const sync = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/connections/{connection_id}/sync", {
          params: { path: { connection_id: row.connection_id } },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["connections"] });
      void queryClient.invalidateQueries({ queryKey: ["checklist"] });
    },
  });
  return (
    <div className="space-y-1 rounded border border-slate-200 p-3 text-sm">
      <p className="text-slate-800">
        {row.connected_as ? `Connected as ${row.connected_as}` : row.display_name}
        {row.demo ? " (demo data)" : ""} · {row.status}
      </p>
      {row.detail && <p className="font-mono text-xs text-slate-500">{row.detail}</p>}
      <p className="text-xs text-slate-600">
        Last sync:{" "}
        {row.last_synced_at ? new Date(row.last_synced_at).toLocaleString("en-GB") : "never"}
      </p>
      {row.last_error && <p className="text-xs text-red-700">Last error: {row.last_error}</p>}
      <button
        className={quiet}
        disabled={sync.isPending}
        onClick={() => {
          sync.mutate();
        }}
      >
        {sync.isPending ? "Syncing…" : "Sync now"}
      </button>
      {sync.data && (
        <p role="status" className="text-xs text-green-700">
          {sync.data.state === "done" ? "Synced: " : "Started: "}
          {sync.data.summary}
        </p>
      )}
      <Alert error={sync.error} />
    </div>
  );
}

function TestOutcome({ result }: { result: Schemas["TestResult"] | undefined }) {
  if (!result) return null;
  return (
    <p
      role={result.ok ? "status" : "alert"}
      className={result.ok ? "text-sm text-green-700" : "text-sm text-red-700"}
    >
      {result.ok ? "✓ " : "✗ "}
      {result.message}
    </p>
  );
}

function OdooForm({ httpAllowed, connected }: { httpAllowed: boolean; connected: boolean }) {
  const queryClient = useQueryClient();
  const [url, setUrl] = useState("");
  const [database, setDatabase] = useState("");
  const [apiKey, setApiKey] = useState("");
  const body = { url: url.trim(), database: database.trim(), api_key: apiKey.trim() };
  const ready = /^https?:\/\//.test(body.url) && body.database !== "" && body.api_key.length >= 8;
  const test = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/connections/odoo/test", { body })),
  });
  const done = () => {
    setApiKey("");
    void queryClient.invalidateQueries({ queryKey: ["connections"] });
    void queryClient.invalidateQueries({ queryKey: ["checklist"] });
  };
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT("/api/v1/connections/odoo", { body })),
    onSuccess: done,
  });
  const remove = useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/v1/connections/odoo")),
    onSuccess: done,
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (ready) save.mutate();
  };
  return (
    <form onSubmit={submit} aria-label="Odoo connection" className="space-y-2">
      <p className="text-xs text-slate-600">
        Use a dedicated Odoo user with read access to customers and invoices. The key is sealed with
        your company&apos;s encryption key and never shown again.
        {httpAllowed ? "" : " The address must start with https://."}
      </p>
      <details className="text-xs text-slate-600">
        <summary className="cursor-pointer text-slate-800">How to get these values</summary>
        <ol className="mt-1 list-decimal space-y-0.5 pl-5">
          <li>
            <b>Odoo URL</b>: the address you open Odoo at, e.g.{" "}
            <span className="font-mono">https://yourcompany.odoo.com</span>.
          </li>
          <li>
            <b>Database</b>: in Odoo, your avatar (top right) → <i>About</i> shows it; on odoo.com
            it is usually the first part of the address.
          </li>
          <li>
            <b>API key</b>: sign in to Odoo as that user → avatar → <i>Preferences</i> →{" "}
            <i>Account Security</i> → <i>New API Key</i> → name it &quot;Cashflow Copilot&quot; →
            copy the key (Odoo shows it only once).
          </li>
        </ol>
      </details>
      <div className="grid grid-cols-2 gap-2">
        <label className="flex flex-col text-sm text-slate-700">
          Odoo URL
          <input
            aria-label="Odoo URL"
            value={url}
            placeholder="https://erp.your-company.com"
            onChange={(e) => {
              test.reset();
              setUrl(e.target.value);
            }}
            className={`${field} font-mono`}
          />
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          Database
          <input
            aria-label="Odoo database"
            value={database}
            onChange={(e) => {
              test.reset();
              setDatabase(e.target.value);
            }}
            className={`${field} font-mono`}
          />
        </label>
      </div>
      <label className="flex flex-col text-sm text-slate-700">
        API key
        <input
          aria-label="Odoo API key"
          type="password"
          autoComplete="new-password"
          value={apiKey}
          onChange={(e) => {
            test.reset();
            setApiKey(e.target.value);
          }}
          className={`${field} font-mono`}
        />
      </label>
      <div className="flex gap-2">
        <button
          type="button"
          className={quiet}
          disabled={!ready || test.isPending}
          onClick={() => {
            test.mutate();
          }}
        >
          {test.isPending ? "Testing…" : "Test connection"}
        </button>
        <button type="submit" className={button} disabled={!ready || save.isPending}>
          {connected ? "Save (replace)" : "Save"}
        </button>
        {connected && (
          <button
            type="button"
            className={quiet}
            disabled={remove.isPending}
            onClick={() => {
              remove.mutate();
            }}
          >
            Disconnect
          </button>
        )}
      </div>
      <TestOutcome result={test.data} />
      <Alert error={test.error ?? save.error ?? remove.error} />
      {save.isSuccess && (
        <p role="status" className="text-sm text-green-700">
          Saved. Connected as {save.data.connected_as}. Press “Sync now” for the first sync
          {save.data.schedules === "ok" ? "; it then syncs every 15 minutes." : "."}
        </p>
      )}
    </form>
  );
}

function SalesforceForm({ connected }: { connected: boolean }) {
  const queryClient = useQueryClient();
  const [domain, setDomain] = useState("");
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [currency, setCurrency] = useState("");
  const body = {
    domain: domain.trim(),
    client_id: clientId.trim(),
    client_secret: secret.trim(),
    currency: currency.trim().toUpperCase() || null,
  };
  const ready =
    body.domain.length >= 10 && body.client_id.length >= 10 && body.client_secret.length >= 10;
  const test = useMutation({
    mutationFn: async () => unwrap(await api.POST("/api/v1/connections/salesforce/test", { body })),
  });
  const done = () => {
    setSecret("");
    void queryClient.invalidateQueries({ queryKey: ["connections"] });
  };
  const save = useMutation({
    mutationFn: async () => unwrap(await api.PUT("/api/v1/connections/salesforce", { body })),
    onSuccess: done,
  });
  const remove = useMutation({
    mutationFn: async () => unwrap(await api.DELETE("/api/v1/connections/salesforce")),
    onSuccess: done,
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (ready) save.mutate();
  };
  return (
    <form onSubmit={submit} aria-label="Salesforce connection" className="space-y-2">
      <p className="text-xs text-slate-600">
        A read-only connection your Salesforce admin creates once. The consumer secret is sealed and
        never shown again.
      </p>
      <details className="text-xs text-slate-600">
        <summary className="cursor-pointer text-slate-800">How to get these values</summary>
        <ol className="mt-1 list-decimal space-y-0.5 pl-5">
          <li>
            <b>My Domain</b>: Salesforce → ⚙ <i>Setup</i> → search &quot;My Domain&quot; → the{" "}
            <i>Current My Domain URL</i> (e.g.{" "}
            <span className="font-mono">yourcompany.my.salesforce.com</span>).
          </li>
          <li>
            <b>Consumer key and secret</b>: <i>Setup</i> → <i>External Client App Manager</i> →{" "}
            <i>New External Client App</i> → name &quot;Cashflow Copilot&quot; → enable OAuth and
            the <i>Client Credentials Flow</i> → set a read-only <i>Run As</i> user → save → copy
            the <i>Consumer Key</i> and <i>Consumer Secret</i>.
          </li>
          <li>
            <b>Currency</b>: only if your org uses one currency (e.g. AED).
          </li>
        </ol>
      </details>
      <div className="grid grid-cols-2 gap-2">
        <label className="flex flex-col text-sm text-slate-700">
          My Domain
          <input
            aria-label="Salesforce My Domain"
            value={domain}
            placeholder="your-org.my.salesforce.com"
            onChange={(e) => {
              setDomain(e.target.value);
            }}
            className={`${field} font-mono`}
          />
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          Currency (single-currency org)
          <input
            aria-label="Salesforce currency"
            value={currency}
            placeholder="AED"
            onChange={(e) => {
              setCurrency(e.target.value);
            }}
            className={`${field} w-24 font-mono`}
          />
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          Consumer key
          <input
            aria-label="Salesforce consumer key"
            autoComplete="off"
            spellCheck={false}
            value={clientId}
            onChange={(e) => {
              setClientId(e.target.value);
            }}
            className={`${field} font-mono`}
          />
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          Consumer secret
          <input
            aria-label="Salesforce consumer secret"
            type="password"
            autoComplete="new-password"
            value={secret}
            onChange={(e) => {
              setSecret(e.target.value);
            }}
            className={`${field} font-mono`}
          />
        </label>
      </div>
      <div className="flex gap-2">
        <button
          type="button"
          className={quiet}
          disabled={!ready || test.isPending}
          onClick={() => {
            test.mutate();
          }}
        >
          Test connection
        </button>
        <button type="submit" className={button} disabled={!ready || save.isPending}>
          Save
        </button>
        {connected && (
          <button
            type="button"
            className={quiet}
            onClick={() => {
              remove.mutate();
            }}
          >
            Disconnect
          </button>
        )}
      </div>
      <TestOutcome result={test.data} />
      <Alert error={test.error ?? save.error ?? remove.error} />
      {save.isSuccess && (
        <p role="status" className="text-sm text-green-700">
          Saved: {save.data.connected_as}
        </p>
      )}
    </form>
  );
}

function SsoForm() {
  const queryClient = useQueryClient();
  const sso = useQuery({
    queryKey: ["sso"],
    queryFn: async () => unwrap(await api.GET("/api/v1/connections/sso")),
  });
  const [provider, setProvider] = useState<"entra" | "google">("entra");
  const [directory, setDirectory] = useState("");
  const [domains, setDomains] = useState("");
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PUT("/api/v1/connections/sso", {
          body: {
            provider,
            directory: provider === "entra" ? directory.trim() : null,
            domains: domains
              .split(",")
              .map((d) => d.trim())
              .filter(Boolean),
          },
        }),
      ),
    onSuccess: (data) => {
      queryClient.setQueryData(["sso"], data);
      void queryClient.invalidateQueries({ queryKey: ["checklist"] });
    },
  });
  const remove = useMutation({
    mutationFn: async (p: "entra" | "google") =>
      unwrap(
        await api.DELETE("/api/v1/connections/sso/{provider}", {
          params: { path: { provider: p } },
        }),
      ),
    onSuccess: (data) => {
      queryClient.setQueryData(["sso"], data);
    },
  });
  if (sso.error) return <Alert error={sso.error} />;
  if (!sso.data) return <p className="text-sm text-slate-500">Loading…</p>;
  const d = sso.data;
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <div className="space-y-3">
      <p className="text-xs text-slate-600">
        Register this redirect URI in your identity provider&apos;s app:{" "}
        <code className="font-mono">{d.redirect_uri}</code>. People sign in with the company code
        and their work account; only people you invited (with an allowed e-mail domain) get in.
      </p>
      {d.configs.map((c) => (
        <div
          key={c.provider}
          className="flex items-center gap-3 rounded border border-slate-200 p-2 text-sm"
        >
          <span>
            {c.provider === "entra" ? "Microsoft Entra" : "Google"}
            {c.directory_id ? ` · directory ${c.directory_id}` : ""} · {c.domains.join(", ")}
          </span>
          <a className="underline" href={c.test_url} target="_blank" rel="noreferrer">
            Test sign-in
          </a>
          <button
            className={quiet}
            onClick={() => {
              remove.mutate(c.provider as "entra" | "google");
            }}
          >
            Remove
          </button>
        </div>
      ))}
      <form onSubmit={submit} aria-label="SSO settings" className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col text-sm text-slate-700">
          Provider
          <select
            aria-label="SSO provider"
            value={provider}
            onChange={(e) => {
              setProvider(e.target.value as "entra" | "google");
            }}
            className={field}
          >
            <option value="entra">Microsoft Entra</option>
            <option value="google">Google Workspace</option>
          </select>
        </label>
        {provider === "entra" && (
          <label className="flex flex-col text-sm text-slate-700">
            Directory (tenant) ID
            <input
              aria-label="Directory ID"
              value={directory}
              placeholder="00000000-0000-0000-0000-000000000000"
              onChange={(e) => {
                setDirectory(e.target.value);
              }}
              className={`${field} w-80 font-mono`}
            />
          </label>
        )}
        <label className="flex flex-col text-sm text-slate-700">
          Allowed e-mail domains
          <input
            aria-label="Allowed e-mail domains"
            value={domains}
            placeholder="your-company.com"
            onChange={(e) => {
              setDomains(e.target.value);
            }}
            className={`${field} w-64 font-mono`}
          />
        </label>
        <button type="submit" className={button} disabled={save.isPending || domains.trim() === ""}>
          Save SSO
        </button>
      </form>
      {!d.available[provider] && (
        <p className="text-xs text-amber-700">
          This app has no {provider === "entra" ? "Microsoft" : "Google"} sign-in client configured
          yet: the operator sets it once (OIDC_* settings) before the test sign-in works.
        </p>
      )}
      <Alert error={save.error ?? remove.error} />
    </div>
  );
}

// ------------------------------------------------------------------ AI apps
export function AiAppsTab() {
  const queryClient = useQueryClient();
  const apps = useQuery({
    queryKey: ["ai-apps"],
    queryFn: async () => unwrap(await api.GET("/api/v1/settings/ai-apps")),
  });
  const save = useMutation({
    mutationFn: async (allowed: string[]) =>
      unwrap(
        await api.PUT("/api/v1/settings/ai-apps", {
          body: { allowed: allowed as Schemas["AiApp"][] },
        }),
      ),
    onSuccess: (data) => {
      queryClient.setQueryData(["ai-apps"], data);
    },
  });
  if (apps.error) return <Alert error={apps.error} />;
  if (!apps.data) return <p className="text-sm text-slate-500">Loading…</p>;
  const allowed = apps.data.apps.filter((a) => a.allowed).map((a) => a.app);
  return (
    <div className="max-w-2xl space-y-3">
      <p className="text-sm text-slate-600">
        Which AI assistants your people may connect to this company (read-only answers, and
        reminders that still need a person&apos;s approval here). Switching one off ends its live
        connections at once.
      </p>
      <ul className="space-y-2">
        {apps.data.apps.map((a) => (
          <li key={a.app} className="flex items-center gap-3 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                aria-label={a.name}
                checked={a.allowed}
                disabled={save.isPending}
                onChange={(e) => {
                  save.mutate(
                    e.target.checked ? [...allowed, a.app] : allowed.filter((x) => x !== a.app),
                  );
                }}
              />
              {a.name}
            </label>
            <span className="text-xs text-slate-500">
              {a.live_grants === 1 ? "1 person connected" : `${a.live_grants} people connected`}
            </span>
          </li>
        ))}
      </ul>
      <Alert error={save.error} />
    </div>
  );
}

// ------------------------------------------------------------------ getting started
const TAB_OF: Record<string, string> = {
  connections: "connections",
  bank: "bank",
  mailbox: "mailbox",
  users: "users",
};

export function GettingStarted({ onNavigate }: { onNavigate: (to: string) => void }) {
  const list = useQuery({
    queryKey: ["checklist"],
    queryFn: async () => unwrap(await api.GET("/api/v1/onboarding/checklist")),
  });
  if (!list.data?.show) return null;
  return (
    <section
      aria-label="Getting started"
      className="rounded-lg border border-sky-200 bg-sky-50 p-4"
    >
      <h2 className="text-base font-semibold text-slate-900">Getting started</h2>
      <ol className="mt-2 space-y-1 text-sm">
        {list.data.items.map((i) => (
          <li key={i.key} className="flex items-center gap-2">
            <span aria-hidden="true">{i.done ? "✓" : "○"}</span>
            {i.done ? (
              <span className="text-slate-500 line-through">{i.label}</span>
            ) : (
              <button
                className="text-left text-sky-800 underline"
                onClick={() => {
                  onNavigate(`/settings?tab=${TAB_OF[i.tab] ?? "connections"}`);
                }}
              >
                {i.label}
              </button>
            )}
            <span className="sr-only">{i.done ? "(done)" : "(to do)"}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
