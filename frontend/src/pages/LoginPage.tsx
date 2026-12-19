import { useState, type SubmitEvent } from "react";

import { ApiError, login } from "../api/client";
import { safeReturnPath } from "../returnPath";
import { ForgotPasswordForm } from "./PasswordReset";

/** What the SSO callback's `?sso_error=` codes mean (2.7). The API never says more: why a
 * login was refused is in the tenant's audit log, not in the browser. */
const SSO_FAILED = "Sign-in failed. Please try again.";
export const SSO_ERRORS: Record<string, string> = {
  unavailable: "Single sign-on isn't set up for this company code.",
  not_allowed:
    "Your account isn't allowed into this company. Ask your administrator to invite you.",
  cancelled: "Sign-in was cancelled.",
  expired: "The sign-in took too long or was interrupted. Please try again.",
  failed: SSO_FAILED,
};

const PROVIDERS = [
  { id: "entra", label: "Sign in with Microsoft" },
  { id: "google", label: "Sign in with Google" },
] as const;

/** Company code, then SSO (2.7) or email + password (local/demo users). `next` = the page
 *  to come back to after sign-in (Demo 4 finding 1); SSO carries it through the provider. */
export function LoginPage({
  onSignedIn,
  ssoError,
  next,
  go = (url) => {
    window.location.assign(url);
  },
}: {
  onSignedIn: () => void;
  ssoError?: string;
  next?: string;
  /** A full-page navigation: SSO leaves the app for Microsoft or Google and comes back. */
  go?: (url: string) => void;
}) {
  // P1-02 (19 Dec live test): no company is pre-filled (it showed the demo tenant to every
  // customer). Nothing is remembered either: the browser stores nothing (see app.test).
  const [tenant, setTenant] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(
    ssoError ? (SSO_ERRORS[ssoError] ?? SSO_FAILED) : null,
  );
  const [busy, setBusy] = useState(false);
  const [forgot, setForgot] = useState(false);

  function startSso(provider: string) {
    if (!tenant.trim()) {
      setError("Enter your company code first.");
      return;
    }
    const back = safeReturnPath(next);
    const query =
      `tenant=${encodeURIComponent(tenant.trim())}` +
      (back === undefined ? "" : `&next=${encodeURIComponent(back)}`);
    go(`/api/v1/auth/sso/${provider}/start?${query}`);
  }

  async function submit(e: SubmitEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(tenant.trim(), email.trim(), password);
      onSignedIn();
    } catch (err) {
      // One message for every failure: the API never says which part was wrong (12.3).
      setError(err instanceof ApiError ? err.problem.title : "Can't reach the server");
    } finally {
      setBusy(false);
    }
  }

  if (forgot) {
    // 6.6d: "Forgot password?" (the same answer whether or not the account exists).
    return (
      <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
        <div className="w-full max-w-sm rounded-xl bg-white p-8 shadow">
          <ForgotPasswordForm
            tenant={tenant}
            email={email}
            onBack={() => {
              setForgot(false);
            }}
          />
        </div>
      </main>
    );
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
      <form
        onSubmit={(e) => void submit(e)}
        className="w-full max-w-sm space-y-4 rounded-xl bg-white p-8 shadow"
        aria-label="Sign in"
      >
        <div>
          <h1 className="text-xl font-semibold text-slate-900">Cashflow Copilot</h1>
          <p className="text-sm text-slate-500">Sign in to your company</p>
        </div>
        <label className="block text-sm">
          <span className="text-slate-700">Company code</span>
          <input
            className="mt-1 w-full rounded border border-slate-300 px-3 py-2"
            value={tenant}
            onChange={(e) => {
              setTenant(e.target.value);
            }}
            required
            autoComplete="organization"
          />
        </label>
        <div className="space-y-2">
          {PROVIDERS.map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => {
                startSso(p.id);
              }}
              className="w-full rounded border border-slate-300 py-2 font-medium text-slate-800 hover:bg-slate-50"
            >
              {p.label}
            </button>
          ))}
        </div>
        <p className="text-center text-xs text-slate-400">or with a password</p>
        <label className="block text-sm">
          <span className="text-slate-700">Email</span>
          <input
            className="mt-1 w-full rounded border border-slate-300 px-3 py-2"
            type="email"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
            }}
            required
            autoComplete="username"
          />
        </label>
        <label className="block text-sm">
          <span className="text-slate-700">Password</span>
          <input
            className="mt-1 w-full rounded border border-slate-300 px-3 py-2"
            type="password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
            }}
            required
            autoComplete="current-password"
          />
        </label>
        {error && (
          <p role="alert" className="rounded bg-red-50 px-3 py-2 text-sm text-red-700">
            {error}
          </p>
        )}
        <button
          type="submit"
          disabled={busy}
          className="w-full rounded bg-slate-900 py-2 font-medium text-white disabled:opacity-50"
        >
          {busy ? "Signing in…" : "Sign in"}
        </button>
        <button
          type="button"
          onClick={() => {
            setForgot(true);
          }}
          className="w-full text-sm text-slate-600 underline"
        >
          Forgot password?
        </button>
      </form>
    </main>
  );
}
