import { useState, type SubmitEvent } from "react";

import { ApiError, login } from "../api/client";

/** Company code + email + password (local/demo users; SSO arrives in 2.7). */
export function LoginPage({ onSignedIn }: { onSignedIn: () => void }) {
  const [tenant, setTenant] = useState("rimalcrest");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
      </form>
    </main>
  );
}
