import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Outlet } from "@tanstack/react-router";

import { api, logout, unwrap } from "../api/client";
import { statusLabel } from "../format";

export function useMe() {
  return useQuery({
    queryKey: ["me"],
    queryFn: async () => unwrap(await api.GET("/api/v1/me")),
    staleTime: 5 * 60_000,
  });
}

/** P1-07: whether the signed-in person may do something, from the server's own table (/me's
 *  `permissions`). False while /me loads, so a refused action never flashes on screen. */
export function can(me: { permissions?: string[] } | undefined, permission: string): boolean {
  return me?.permissions?.includes(permission) ?? false;
}

const NAV = [
  // 4.6: the AR dashboard (every role may read it; controllers and admins land on it).
  { to: "/dashboard", label: "Dashboard", roles: null },
  { to: "/queue", label: "Review queue", roles: null },
  { to: "/invoices", label: "Invoices", roles: null },
  // 3.9: disputes for everyone; what the pipeline left for a person, for those who act on it.
  { to: "/disputes", label: "Disputes", roles: null },
  // 4.1: collection cases (dunning).
  { to: "/collections", label: "Collections", roles: null },
  { to: "/inbox", label: "Needs a person", roles: ["analyst", "controller", "tenant_admin"] },
  // The API refuses the audit log to other roles; the link is hidden to match.
  { to: "/audit", label: "Audit log", roles: ["controller", "tenant_admin"] },
  // 3.7b: limits, dual approval, email caps, bank accounts (the API refuses others too).
  // P2-11: every role sees Settings → Documents; the other tabs stay tenant-admin only.
  { to: "/settings", label: "Settings", roles: null },
] as const;

export function AppLayout() {
  const me = useMe();
  const queryClient = useQueryClient();

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl items-center gap-6 px-4 py-3">
          <span className="font-semibold text-slate-900">Cashflow Copilot</span>
          <nav className="flex gap-4 text-sm">
            {NAV.filter(
              (n) =>
                n.roles === null ||
                (me.data !== undefined && (n.roles as readonly string[]).includes(me.data.role)),
            ).map((n) => (
              <Link
                key={n.to}
                to={n.to}
                className="text-slate-600 hover:text-slate-900"
                activeProps={{ className: "font-medium text-slate-900 underline" }}
              >
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm text-slate-600">
            {me.data && (
              <span data-testid="who">
                {me.data.display_name} · {statusLabel(me.data.role)} · {me.data.tenant_name}
              </span>
            )}
            <button
              className="rounded border border-slate-300 px-2 py-1 hover:bg-slate-100"
              onClick={() => {
                void logout().then(() => {
                  queryClient.clear();
                });
              }}
            >
              Sign out
            </button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-6">
        <Outlet />
      </main>
    </div>
  );
}
