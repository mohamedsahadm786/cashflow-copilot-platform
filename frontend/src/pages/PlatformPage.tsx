import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type SubmitEvent } from "react";

import { ApiError, unwrap, type Schemas } from "../api/client";
import {
  isStaffSignedIn,
  platformApi,
  refreshStaff,
  setStaffToken,
  staffLogout,
} from "../api/platform";
import { ForgotPasswordForm } from "./PasswordReset";

/**
 * The platform console (6.6c, ADR-043): for our own staff, at /platform.
 *
 * 1. Setup (only while no platform user exists and a setup token is configured): the setup
 *    token from Secrets Manager + the first platform admin's name, e-mail and password.
 * 2. Sign in (staff e-mail + password).
 * 3. Companies: the list (name, code, status, residency tier, currency: never their data)
 *    and "Create company": name, code, currency, residency tier, first admin. The answer says
 *    whether the invitation was e-mailed; if not, it shows the one-time link to hand over.
 */
const TIERS = [
  { id: "global", label: "Global (any region's AI models)" },
  { id: "uae_managed", label: "UAE managed (UAE-hosted managed models)" },
  { id: "uae_selfhosted", label: "UAE self-hosted (models in the customer's UAE cloud)" },
] as const;

const field = "w-full rounded border border-slate-300 px-2 py-1";

function problemText(error: unknown): string {
  if (error instanceof ApiError) return error.problem.detail ?? error.problem.title;
  return "Can't reach the server";
}

export function PlatformPage() {
  const [signedIn, setSignedIn] = useState(isStaffSignedIn());
  const [checked, setChecked] = useState(isStaffSignedIn());
  const status = useQuery({
    queryKey: ["platform-status"],
    queryFn: async () => unwrap(await platformApi.GET("/api/v1/platform/status")),
  });

  useEffect(() => {
    if (checked) return;
    void refreshStaff().then((ok) => {
      setSignedIn(ok);
      setChecked(true);
    });
  }, [checked]);

  if (!checked || status.isPending) return <p className="p-8 text-sm text-slate-500">Loading…</p>;
  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-5xl items-center gap-4 px-4 py-3">
          <span className="font-semibold text-slate-900">Cashflow Copilot · Platform console</span>
          {signedIn && (
            <button
              className="ml-auto rounded border border-slate-300 px-2 py-1 text-sm"
              onClick={() => {
                void staffLogout().then(() => {
                  setSignedIn(false);
                });
              }}
            >
              Sign out
            </button>
          )}
        </div>
      </header>
      <main className="mx-auto max-w-5xl px-4 py-6">
        {signedIn ? (
          <Companies />
        ) : status.data?.needs_setup ? (
          <Setup
            onDone={() => {
              void status.refetch();
            }}
          />
        ) : (
          <StaffLogin
            onSignedIn={() => {
              setSignedIn(true);
            }}
          />
        )}
      </main>
    </div>
  );
}

function Setup({ onDone }: { onDone: () => void }) {
  const [form, setForm] = useState({ token: "", email: "", display_name: "", password: "" });
  const save = useMutation({
    mutationFn: async () =>
      unwrap(await platformApi.POST("/api/v1/platform/setup", { body: form })),
    onSuccess: onDone,
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <form onSubmit={submit} aria-label="Platform setup" className="max-w-md space-y-3">
      <h1 className="text-lg font-semibold text-slate-900">Set up the first platform admin</h1>
      <p className="text-sm text-slate-600">
        Once only: the setup token is in Secrets Manager (<code>app-env</code>,
        PLATFORM_BOOTSTRAP_TOKEN). After this, the setup is closed for good.
      </p>
      {(
        [
          ["token", "Setup token", "password"],
          ["display_name", "Your name", "text"],
          ["email", "Your e-mail", "email"],
          ["password", "Password (15+ characters)", "password"],
        ] as const
      ).map(([k, label, type]) => (
        <label key={k} className="flex flex-col text-sm text-slate-700">
          {label}
          <input
            aria-label={label}
            type={type}
            // P1-06: the setup token is a one-time code, the password a new one: neither may be
            // auto-filled with a saved password (19 Dec live: the token was refused).
            autoComplete={
              k === "token" ? "one-time-code" : k === "password" ? "new-password" : "on"
            }
            spellCheck={false}
            value={form[k]}
            onChange={(e) => {
              setForm({ ...form, [k]: e.target.value });
            }}
            className={field}
          />
        </label>
      ))}
      {save.error && (
        <p role="alert" className="text-sm text-red-700">
          {problemText(save.error)}
        </p>
      )}
      <button
        type="submit"
        disabled={save.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        Create the platform admin
      </button>
    </form>
  );
}

function StaffLogin({ onSignedIn }: { onSignedIn: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [forgot, setForgot] = useState(false);
  const login = useMutation({
    mutationFn: async () =>
      unwrap(await platformApi.POST("/api/v1/platform/auth/login", { body: { email, password } })),
    onSuccess: (t) => {
      setStaffToken(t.access_token);
      onSignedIn();
    },
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    login.mutate();
  };
  if (forgot) {
    return (
      <div className="max-w-sm">
        <ForgotPasswordForm
          platform
          email={email}
          onBack={() => {
            setForgot(false);
          }}
        />
      </div>
    );
  }
  return (
    <form onSubmit={submit} aria-label="Staff sign in" className="max-w-sm space-y-3">
      <h1 className="text-lg font-semibold text-slate-900">Staff sign in</h1>
      <label className="flex flex-col text-sm text-slate-700">
        E-mail
        <input
          aria-label="E-mail"
          value={email}
          onChange={(e) => {
            setEmail(e.target.value);
          }}
          className={field}
        />
      </label>
      <label className="flex flex-col text-sm text-slate-700">
        Password
        <input
          aria-label="Password"
          type="password"
          value={password}
          onChange={(e) => {
            setPassword(e.target.value);
          }}
          className={field}
        />
      </label>
      {login.error && (
        <p role="alert" className="text-sm text-red-700">
          {problemText(login.error)}
        </p>
      )}
      <button
        type="submit"
        disabled={login.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        Sign in
      </button>
      <button
        type="button"
        onClick={() => {
          setForgot(true);
        }}
        className="block text-sm text-slate-600 underline"
      >
        Forgot password?
      </button>
    </form>
  );
}

/** A company code from its name: "Harborline Trading LLC" → "harborline-trading-llc". */
export function slugOf(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 63);
}

/** The same rule the API holds: 2-63 lower-case letters, digits and single dashes. */
export function slugError(slug: string): string | null {
  if (!/^[a-z0-9][a-z0-9-]{1,62}$/.test(slug) || slug.endsWith("-") || slug.includes("--")) {
    return "2-63 lower-case letters, digits and single dashes";
  }
  return null;
}

function Companies() {
  const queryClient = useQueryClient();
  const list = useQuery({
    queryKey: ["platform-tenants"],
    queryFn: async () => unwrap(await platformApi.GET("/api/v1/platform/tenants")),
  });
  if (list.error) {
    return (
      <p role="alert" className="text-sm text-red-700">
        {problemText(list.error)}
      </p>
    );
  }
  if (!list.data) return <p className="text-sm text-slate-500">Loading…</p>;
  return (
    <div className="space-y-6">
      <section aria-label="Companies" className="space-y-2">
        <h1 className="text-lg font-semibold text-slate-900">Companies</h1>
        {list.data.companies.length === 0 ? (
          <p className="text-sm text-slate-600">No company yet.</p>
        ) : (
          <table className="text-sm">
            <thead>
              <tr className="text-left text-slate-500">
                <th className="pr-4">Company</th>
                <th className="pr-4">Code</th>
                <th className="pr-4">Status</th>
                <th className="pr-4">Residency</th>
                <th className="pr-4">Currency</th>
                <th className="pr-4">Created</th>
              </tr>
            </thead>
            <tbody>
              {list.data.companies.map((c) => (
                <tr key={c.tenant_id}>
                  <td className="pr-4">{c.name}</td>
                  <td className="pr-4 font-mono">{c.slug}</td>
                  <td className="pr-4">{c.status}</td>
                  <td className="pr-4">{c.residency_tier}</td>
                  <td className="pr-4">{c.base_currency}</td>
                  <td className="pr-4">{c.created_at.slice(0, 10)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <CreateCompany
        currencies={list.data.currencies}
        onCreated={() => {
          void queryClient.invalidateQueries({ queryKey: ["platform-tenants"] });
        }}
      />
      <EmailSender />
    </div>
  );
}

function CreateCompany({ currencies, onCreated }: { currencies: string[]; onCreated: () => void }) {
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [slugTouched, setSlugTouched] = useState(false);
  const [currency, setCurrency] = useState("AED");
  const [tier, setTier] = useState<Schemas["ResidencyTier"]>("global");
  const [adminName, setAdminName] = useState("");
  const [adminEmail, setAdminEmail] = useState("");
  const code = slugTouched ? slug : slugOf(name);
  const problem = name.trim().length < 2 ? "Give the company's name" : slugError(code);
  const create = useMutation({
    mutationFn: async () =>
      unwrap(
        await platformApi.POST("/api/v1/platform/tenants", {
          body: {
            name: name.trim(),
            slug: code,
            base_currency: currency,
            residency_tier: tier,
            admin_name: adminName.trim(),
            admin_email: adminEmail.trim(),
          },
        }),
      ),
    onSuccess: onCreated,
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (problem === null && adminEmail.includes("@")) create.mutate();
  };
  return (
    <form onSubmit={submit} aria-label="Create company" className="max-w-lg space-y-3">
      <h2 className="text-base font-semibold text-slate-900">Create company</h2>
      <label className="flex flex-col text-sm text-slate-700">
        Company name
        <input
          aria-label="Company name"
          value={name}
          onChange={(e) => {
            create.reset();
            setName(e.target.value);
          }}
          className={field}
        />
      </label>
      <label className="flex flex-col text-sm text-slate-700">
        Company code (the sign-in code)
        <input
          aria-label="Company code"
          value={code}
          onChange={(e) => {
            create.reset();
            setSlugTouched(true);
            setSlug(e.target.value.toLowerCase());
          }}
          className={`${field} font-mono`}
        />
      </label>
      <div className="flex gap-4">
        <label className="flex flex-col text-sm text-slate-700">
          Currency
          <select
            aria-label="Currency"
            value={currency}
            onChange={(e) => {
              setCurrency(e.target.value);
            }}
            className="rounded border border-slate-300 px-2 py-1"
          >
            {currencies.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          Data residency
          <select
            aria-label="Data residency"
            value={tier}
            onChange={(e) => {
              setTier(e.target.value as Schemas["ResidencyTier"]);
            }}
            className="rounded border border-slate-300 px-2 py-1"
          >
            {TIERS.map((t) => (
              <option key={t.id} value={t.id}>
                {t.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label className="flex flex-col text-sm text-slate-700">
        First admin&apos;s name
        <input
          aria-label="First admin's name"
          value={adminName}
          onChange={(e) => {
            setAdminName(e.target.value);
          }}
          className={field}
        />
      </label>
      <label className="flex flex-col text-sm text-slate-700">
        First admin&apos;s e-mail
        <input
          aria-label="First admin's e-mail"
          value={adminEmail}
          onChange={(e) => {
            setAdminEmail(e.target.value);
          }}
          className={field}
        />
      </label>
      {problem && name.length > 0 && <p className="text-xs text-red-700">{problem}</p>}
      {create.error && (
        <p role="alert" className="text-sm text-red-700">
          {problemText(create.error)}
        </p>
      )}
      <button
        type="submit"
        disabled={problem !== null || !adminEmail.includes("@") || create.isPending}
        className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
      >
        {create.isPending ? "Creating…" : "Create company"}
      </button>
      {create.data && <InviteResult invite={create.data.invite} company={create.data.name} />}
    </form>
  );
}

/** What happened to an invitation: e-mailed, or the one-time link to hand over. */
export function InviteResult({
  invite,
  company,
}: {
  invite: Schemas["InviteOut"];
  company?: string;
}) {
  const until = new Date(invite.expires_at).toLocaleString("en-GB", { timeZone: "Asia/Dubai" });
  return (
    <div
      role="status"
      className="space-y-1 rounded border border-green-200 bg-green-50 p-3 text-sm"
    >
      <p className="text-green-800">
        {company ? `${company} was created. ` : ""}
        {invite.mail_sent
          ? `The invitation was e-mailed to ${invite.email}.`
          : `No e-mail was sent. Give ${invite.email} this one-time link yourself:`}
      </p>
      {invite.invite_link && (
        <p>
          <span className="text-xs font-medium text-slate-700">
            Invitation link (works once, until {until} UAE time)
          </span>
          <input
            readOnly
            aria-label="Invitation link"
            value={invite.invite_link}
            onFocus={(e) => {
              e.target.select();
            }}
            className="mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1 font-mono text-xs"
          />
        </p>
      )}
    </div>
  );
}

/** What `?mailbox=` means after Google sends the browser back (6.6d). */
export const MAILBOX_RESULTS: Record<string, string> = {
  connected: "E-mail sender connected.",
  reconnected: "E-mail sender connected again.",
  cancelled: "The Google sign-in was cancelled.",
  expired: "The connection took too long or was interrupted. Please try again.",
  failed: "The connection failed. Please try again.",
  refused: "Google's answer was refused (see the reason). Nothing was stored.",
};

/** The platform's own sending mailbox (6.6d): platform e-mails (invitations, password
 *  resets) leave from it when PLATFORM_MAILER=gmail. Send only: it never reads mail. */
function EmailSender() {
  const queryClient = useQueryClient();
  const [result] = useState(() => {
    const q = new URLSearchParams(globalThis.location.search);
    return { mailbox: q.get("mailbox"), reason: q.get("reason"), mailer: q.get("mailer") };
  });
  const box = useQuery({
    queryKey: ["platform-mailbox"],
    queryFn: async () => unwrap(await platformApi.GET("/api/v1/platform/mailbox")),
  });
  const connect = useMutation({
    mutationFn: async () => unwrap(await platformApi.POST("/api/v1/platform/mailbox/start")),
    onSuccess: (r) => {
      window.location.assign(r.authorization_url);
    },
  });
  const disconnect = useMutation({
    mutationFn: async () => unwrap(await platformApi.DELETE("/api/v1/platform/mailbox")),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["platform-mailbox"] });
    },
  });
  if (box.error) {
    return (
      <p role="alert" className="text-sm text-red-700">
        {problemText(box.error)}
      </p>
    );
  }
  if (!box.data) return <p className="text-sm text-slate-500">Loading…</p>;
  const b = box.data;
  return (
    <section aria-label="E-mail sender" className="max-w-lg space-y-2">
      <h2 className="text-base font-semibold text-slate-900">E-mail sender</h2>
      {result.mailbox && (
        <p role="status" className="text-sm text-slate-700">
          {MAILBOX_RESULTS[result.mailbox] ?? result.mailbox}
          {result.reason ? ` (${result.reason})` : ""}
        </p>
      )}
      {b.connected ? (
        <p className="text-sm text-slate-700">
          Sending as <strong className="font-mono">{b.address}</strong> ({b.sent_today} of{" "}
          {b.daily_cap} today).
        </p>
      ) : (
        <p className="text-sm text-slate-700">
          Not connected: invitations show a link to copy, and password-reset e-mails can&apos;t be
          sent.
        </p>
      )}
      {b.mailer !== "gmail" && (
        <p className="text-xs text-amber-700">
          PLATFORM_MAILER is &quot;{b.mailer}&quot;: this mailbox is used only when it is
          &quot;gmail&quot;.
        </p>
      )}
      {b.last_error && (
        <p role="alert" className="text-sm text-red-700">
          Last error: {b.last_error}
        </p>
      )}
      {!b.available && (
        <p className="text-xs text-slate-500">
          Not available here: the Google OAuth client (GMAIL_OAUTH_CLIENT_ID / _SECRET) or
          SSO_FLOW_KEY is not set.
        </p>
      )}
      <p className="text-xs text-slate-500">
        Google asks for permission to send e-mail only (never to read it). Authorized redirect URI
        to register at Google: <code className="break-all">{b.redirect_uri}</code>
      </p>
      <div className="flex gap-2">
        <button
          type="button"
          disabled={!b.available || connect.isPending}
          onClick={() => {
            connect.mutate();
          }}
          className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
        >
          {b.connected ? "Connect another account" : "Connect with Google"}
        </button>
        {b.connected && (
          <button
            type="button"
            disabled={disconnect.isPending}
            onClick={() => {
              disconnect.mutate();
            }}
            className="rounded border border-slate-300 px-3 py-1.5 text-sm"
          >
            Disconnect
          </button>
        )}
      </div>
      {(connect.error ?? disconnect.error) && (
        <p role="alert" className="text-sm text-red-700">
          {problemText(connect.error ?? disconnect.error)}
        </p>
      )}
    </section>
  );
}
