import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type ReactNode, type SubmitEvent } from "react";

import { ApiError, api, unwrap } from "../api/client";
import { tokenFromHash } from "./InvitePage";

/**
 * Password reset by e-mail (6.6d, OWASP Forgot Password Cheat Sheet).
 *
 * `ForgotPasswordForm`: company code (tenants only) + e-mail → always the same message,
 * whether or not the account exists (the API answers 202 with one text for everyone).
 * `ResetPasswordPage`: `/reset-password#token=…` (or `/platform/reset-password#token=…`):
 * the token is in the URL fragment (never sent to a server), read once and removed from the
 * address bar; a new password (15+ characters, twice) → "Password changed" → sign in. A
 * reset never signs anyone in by itself.
 */

const field = "mt-1 w-full rounded border border-slate-300 px-3 py-2";

function problemText(error: unknown): string {
  if (error instanceof ApiError) return error.problem.detail ?? error.problem.title;
  return "Can't reach the server";
}

export function ForgotPasswordForm({
  platform = false,
  tenant: initialTenant = "",
  email: initialEmail = "",
  onBack,
}: {
  platform?: boolean;
  tenant?: string;
  email?: string;
  onBack: () => void;
}) {
  const [tenant, setTenant] = useState(initialTenant);
  const [email, setEmail] = useState(initialEmail);
  const ask = useMutation({
    mutationFn: async () =>
      platform
        ? unwrap(
            await api.POST("/api/v1/platform/password-reset/request", {
              body: { email: email.trim() },
            }),
          )
        : unwrap(
            await api.POST("/api/v1/password-reset/request", {
              body: { tenant: tenant.trim(), email: email.trim() },
            }),
          ),
  });
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    ask.mutate();
  };
  return (
    <form onSubmit={submit} aria-label="Forgot password" className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Reset your password</h1>
        <p className="text-sm text-slate-500">
          We&apos;ll e-mail a link that works once, for 30 minutes.
        </p>
      </div>
      {!platform && (
        <label className="block text-sm">
          <span className="text-slate-700">Company code</span>
          <input
            aria-label="Company code"
            className={field}
            value={tenant}
            onChange={(e) => {
              setTenant(e.target.value);
            }}
            required
            autoComplete="organization"
          />
        </label>
      )}
      <label className="block text-sm">
        <span className="text-slate-700">Email</span>
        <input
          aria-label="Email"
          className={field}
          type="email"
          value={email}
          onChange={(e) => {
            setEmail(e.target.value);
          }}
          required
          autoComplete="username"
        />
      </label>
      {ask.data && (
        <p role="status" className="rounded bg-green-50 px-3 py-2 text-sm text-green-800">
          {ask.data.message}
        </p>
      )}
      {ask.error && (
        <p role="alert" className="rounded bg-red-50 px-3 py-2 text-sm text-red-700">
          {problemText(ask.error)}
        </p>
      )}
      <button
        type="submit"
        disabled={ask.isPending}
        className="w-full rounded bg-slate-900 py-2 font-medium text-white disabled:opacity-50"
      >
        {ask.isPending ? "Sending…" : "Send the link"}
      </button>
      <button type="button" onClick={onBack} className="w-full text-sm text-slate-600 underline">
        Back to sign in
      </button>
    </form>
  );
}

export function ResetPasswordPage({
  platform = false,
  hash = globalThis.location.hash,
  onSignIn,
}: {
  platform?: boolean;
  hash?: string;
  onSignIn: () => void;
}) {
  const [token] = useState(() => {
    const t = tokenFromHash(hash);
    // Out of the address bar (and the history) as soon as it is read.
    if (t !== null) globalThis.history.replaceState(null, "", globalThis.location.pathname);
    return t;
  });
  const details = useQuery({
    queryKey: ["reset", platform, token],
    enabled: token !== null,
    retry: false,
    queryFn: async () =>
      unwrap(
        platform
          ? await api.POST("/api/v1/platform/password-reset/inspect", {
              body: { token: token ?? "" },
            })
          : await api.POST("/api/v1/password-reset/inspect", { body: { token: token ?? "" } }),
      ),
  });
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const done = useMutation({
    mutationFn: async () => {
      const body = { token: token ?? "", password };
      return unwrap(
        platform
          ? await api.POST("/api/v1/platform/password-reset/complete", { body })
          : await api.POST("/api/v1/password-reset/complete", { body }),
      );
    },
  });

  const box = (children: ReactNode) => (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
      <section
        aria-label="Reset password"
        className="w-full max-w-md space-y-4 rounded-xl bg-white p-8 shadow"
      >
        {children}
      </section>
    </main>
  );
  const signIn = (
    <button
      type="button"
      onClick={onSignIn}
      className="w-full rounded bg-slate-900 px-3 py-2 text-sm text-white"
    >
      Go to sign in
    </button>
  );

  if (
    token === null ||
    details.isError ||
    (done.error instanceof ApiError && done.error.problem.status === 410)
  ) {
    const error = done.error ?? details.error;
    return box(
      <div role="alert" className="space-y-3">
        <h1 className="text-lg font-semibold text-slate-900">This reset link can&apos;t be used</h1>
        <p className="text-sm text-slate-600">
          {error instanceof ApiError && error.problem.detail
            ? error.problem.detail
            : "The link is incomplete. Open it again from the e-mail, or ask for a new one."}
        </p>
        {signIn}
      </div>,
    );
  }
  if (done.isSuccess) {
    return box(
      <div role="status" className="space-y-3">
        <h1 className="text-lg font-semibold text-slate-900">Password changed</h1>
        <p className="text-sm text-slate-600">
          Every session and connected AI app was signed out. Sign in with your new password.
        </p>
        {signIn}
      </div>,
    );
  }
  if (!details.data) return box(<p className="text-sm text-slate-500">Loading…</p>);
  const tooShort = password.length > 0 && password.length < 15;
  const mismatch = again.length > 0 && again !== password;
  const ready = password.length >= 15 && password === again;
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (ready) done.mutate();
  };
  return box(
    <form onSubmit={submit} className="space-y-3" aria-label="Choose a new password">
      <h1 className="text-xl font-semibold text-slate-900">Choose a new password</h1>
      <p className="text-sm text-slate-700">
        For <strong>{details.data.email}</strong> at {details.data.where}.
      </p>
      <label className="flex flex-col text-sm text-slate-700">
        New password (at least 15 characters)
        <input
          aria-label="New password"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => {
            done.reset();
            setPassword(e.target.value);
          }}
          className="rounded border border-slate-300 px-2 py-1"
        />
      </label>
      <label className="flex flex-col text-sm text-slate-700">
        The same password again
        <input
          aria-label="New password again"
          type="password"
          autoComplete="new-password"
          value={again}
          onChange={(e) => {
            setAgain(e.target.value);
          }}
          className="rounded border border-slate-300 px-2 py-1"
        />
      </label>
      {tooShort && <p className="text-xs text-red-700">At least 15 characters.</p>}
      {mismatch && <p className="text-xs text-red-700">The two passwords differ.</p>}
      {done.error && (
        <p role="alert" className="text-sm text-red-700">
          {problemText(done.error)}
        </p>
      )}
      <button
        type="submit"
        disabled={!ready || done.isPending}
        className="w-full rounded bg-slate-900 px-3 py-2 text-sm text-white disabled:opacity-50"
      >
        {done.isPending ? "Saving…" : "Set the new password"}
      </button>
    </form>,
  );
}
