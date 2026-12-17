import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ApiError, api, isSignedIn, refresh, unwrap } from "../api/client";
import { LoginPage } from "./LoginPage";

/**
 * The OAuth consent screen for an MCP client (4.4, ADR-030): "Claude Code wants to read
 * your receivables as Omar Haddad (controller) at Rimalcrest". The person signs in first if
 * needed (our normal session, never the MCP token), then Allow or Deny; both are audited by
 * the API, which answers with where the browser goes next (the client's registered redirect
 * URI, with a one-time code or `access_denied`).
 *
 * The MCP spec asks the screen to show the redirect URI's host and to warn when it is a
 * localhost address: a program on this computer receives the code.
 */
export function ConsentPage({
  request,
  go = (url) => {
    window.location.assign(url);
  },
}: {
  request: string;
  /** A full-page navigation: back to the client (its local callback), or out to SSO. */
  go?: (url: string) => void;
}) {
  const [signedIn, setSignedIn] = useState(isSignedIn());
  const [checked, setChecked] = useState(isSignedIn());

  useEffect(() => {
    if (checked) return;
    void refresh().then((ok) => {
      setSignedIn(ok);
      setChecked(true);
    });
  }, [checked]);

  if (!checked) {
    return <p className="p-8 text-sm text-slate-500">Loading…</p>;
  }
  if (!signedIn)
    return (
      <LoginPage
        // SSO leaves for the provider: the callback must come back to this request.
        next={`/oauth/consent?request=${encodeURIComponent(request)}`}
        go={go}
        onSignedIn={() => {
          setSignedIn(true);
        }}
      />
    );
  return <Consent request={request} go={go} />;
}

function Consent({ request, go }: { request: string; go: (url: string) => void }) {
  const details = useQuery({
    queryKey: ["oauth-consent", request],
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/oauth/consent", { params: { query: { request } } })),
    retry: false,
  });
  const decide = useMutation({
    mutationFn: async (allow: boolean) =>
      unwrap(await api.POST("/api/v1/oauth/consent", { body: { request, allow } })),
    onSuccess: (r) => {
      go(r.redirect_to);
    },
  });

  if (details.isPending) return <p className="p-8 text-sm text-slate-500">Loading…</p>;
  if (details.isError)
    return (
      <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
        <div role="alert" className="max-w-md rounded-xl bg-white p-8 shadow">
          <h1 className="text-lg font-semibold text-slate-900">This request can't be used</h1>
          <p className="mt-2 text-sm text-slate-600">
            {details.error instanceof ApiError ? details.error.message : "Can't reach the server."}{" "}
            Start the connection again from your assistant.
          </p>
        </div>
      </main>
    );

  const d = details.data;
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
      <section
        aria-label="Allow access"
        className="w-full max-w-lg space-y-4 rounded-xl bg-white p-8 shadow"
      >
        <h1 className="text-xl font-semibold text-slate-900">
          {d.client_name} wants to access your receivables
        </h1>
        <p className="text-sm text-slate-700">
          As <strong>{d.user_name}</strong> ({d.role}) at <strong>{d.tenant_name}</strong>. It will
          see what you can see, and no more.
        </p>
        <ul className="space-y-2">
          {d.scopes.map((s) => (
            <li key={s.name} className="rounded border border-slate-200 p-3 text-sm">
              <code className="font-mono text-xs text-slate-500">{s.name}</code>
              <div className="text-slate-800">{s.description}</div>
              {!s.allowed_for_role && (
                <div className="mt-1 text-xs text-amber-700">
                  Your role ({d.role}) can't do this: the assistant will be refused.
                </div>
              )}
            </li>
          ))}
        </ul>
        <p className="text-xs text-slate-600">
          The answer goes to <code className="font-mono">{d.redirect_host}</code> (client{" "}
          <code className="font-mono">{d.client_id}</code>).
        </p>
        {d.redirect_is_local && (
          <p className="rounded bg-amber-50 p-2 text-xs text-amber-800">
            That address is a program on this computer. Allow only if you just started this
            connection yourself.
          </p>
        )}
        <p className="text-xs text-slate-500">
          Nothing is ever sent or paid through this access: reminders it asks for still need a
          person's approval here. Signing out ends it.
        </p>
        {!d.app_allowed && (
          <p role="alert" className="rounded bg-red-50 p-2 text-sm text-red-800">
            {d.app_name} is switched off for {d.tenant_name} (Settings → AI apps). Allowing it will
            be refused; ask your admin.
          </p>
        )}
        {decide.isError && (
          <p role="alert" className="text-sm text-red-700">
            {decide.error instanceof ApiError ? decide.error.message : "Can't reach the server"}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button
            className="rounded border border-slate-300 px-4 py-2 text-sm"
            disabled={decide.isPending}
            onClick={() => {
              decide.mutate(false);
            }}
          >
            Deny
          </button>
          <button
            className="rounded bg-slate-900 px-4 py-2 text-sm text-white"
            disabled={decide.isPending}
            onClick={() => {
              decide.mutate(true);
            }}
          >
            Allow
          </button>
        </div>
      </section>
    </main>
  );
}
