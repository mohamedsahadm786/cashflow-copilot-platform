import { useMutation, useQuery } from "@tanstack/react-query";
import { useState, type ReactNode, type SubmitEvent } from "react";

import { ApiError, api, setAccessToken, unwrap } from "../api/client";
import { statusLabel } from "../format";

/**
 * Accepting an invitation (6.6c, ADR-043): `/invite#token=…`.
 *
 * The token is in the URL fragment, which the browser never sends to a server, so it can't
 * reach a proxy or access log. The page reads it once, removes it from the address bar and
 * posts it. It shows the company, the e-mail and the role, then: set a password (15+
 * characters, the 12.3 rules) and sign in, or, when the company uses single sign-on, sign
 * in with Microsoft / Google (the first SSO sign-in links the account to the invitation).
 */
export function tokenFromHash(hash: string): string | null {
  const m = /^#token=([A-Za-z0-9_-]{20,200})$/.exec(hash);
  return m?.[1] ?? null;
}

const SSO_LABELS: Record<string, string> = {
  entra: "Sign in with Microsoft",
  google: "Sign in with Google",
};

export function InvitePage({
  hash = globalThis.location.hash,
  onJoined,
  go = (url) => {
    window.location.assign(url);
  },
}: {
  hash?: string;
  onJoined: () => void;
  go?: (url: string) => void;
}) {
  const [token] = useState(() => {
    const t = tokenFromHash(hash);
    // Out of the address bar (and the history) as soon as it is read.
    if (t !== null) {
      globalThis.history.replaceState(null, "", globalThis.location.pathname);
    }
    return t;
  });
  const details = useQuery({
    queryKey: ["invite", token],
    enabled: token !== null,
    retry: false,
    queryFn: async () =>
      unwrap(await api.POST("/api/v1/invites/inspect", { body: { token: token ?? "" } })),
  });
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const accept = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST("/api/v1/invites/accept", { body: { token: token ?? "", password } })),
    onSuccess: (t) => {
      setAccessToken(t.access_token);
      onJoined();
    },
  });

  const box = (children: ReactNode) => (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
      <section
        aria-label="Invitation"
        className="w-full max-w-md space-y-4 rounded-xl bg-white p-8 shadow"
      >
        {children}
      </section>
    </main>
  );

  if (token === null || details.isError) {
    return box(
      <div role="alert">
        <h1 className="text-lg font-semibold text-slate-900">This invitation can&apos;t be used</h1>
        <p className="mt-2 text-sm text-slate-600">
          {details.error instanceof ApiError && details.error.problem.detail
            ? details.error.problem.detail
            : "The link is incomplete. Open it again from the e-mail, or ask your admin for a new one."}
        </p>
      </div>,
    );
  }
  if (!details.data) return box(<p className="text-sm text-slate-500">Loading…</p>);
  const d = details.data;
  const tooShort = password.length > 0 && password.length < 15;
  const mismatch = again.length > 0 && again !== password;
  const ready = password.length >= 15 && password === again;
  const submit = (e: SubmitEvent) => {
    e.preventDefault();
    if (ready) accept.mutate();
  };
  return box(
    <>
      <h1 className="text-xl font-semibold text-slate-900">Join {d.company_name}</h1>
      <p className="text-sm text-slate-700">
        <strong>{d.display_name}</strong> ({d.email}), as {statusLabel(d.role)}. Company code:{" "}
        <code className="font-mono">{d.company_slug}</code>.
      </p>
      {d.sso.length > 0 && (
        <div className="space-y-2">
          {d.sso.map((s) => (
            <button
              key={s.provider}
              type="button"
              className="w-full rounded border border-slate-300 px-3 py-2 text-sm"
              onClick={() => {
                go(s.start_url);
              }}
            >
              {SSO_LABELS[s.provider] ?? s.provider}
            </button>
          ))}
          <p className="text-center text-xs text-slate-500">or set a password</p>
        </div>
      )}
      <form onSubmit={submit} className="space-y-3" aria-label="Set your password">
        <label className="flex flex-col text-sm text-slate-700">
          Password (at least 15 characters)
          <input
            aria-label="Password"
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => {
              accept.reset();
              setPassword(e.target.value);
            }}
            className="rounded border border-slate-300 px-2 py-1"
          />
        </label>
        <label className="flex flex-col text-sm text-slate-700">
          The same password again
          <input
            aria-label="Password again"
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
        {accept.error && (
          <p role="alert" className="text-sm text-red-700">
            {accept.error instanceof ApiError
              ? (accept.error.problem.detail ?? accept.error.problem.title)
              : "Can't reach the server"}
          </p>
        )}
        <button
          type="submit"
          disabled={!ready || accept.isPending}
          className="w-full rounded bg-slate-900 px-3 py-2 text-sm text-white disabled:opacity-50"
        >
          {accept.isPending ? "Joining…" : "Set password and sign in"}
        </button>
      </form>
    </>,
  );
}
