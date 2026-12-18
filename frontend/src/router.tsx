import { QueryClient } from "@tanstack/react-query";
import {
  Outlet,
  createRootRoute,
  createRoute,
  createRouter,
  redirect,
  useParams,
  useRouter,
} from "@tanstack/react-router";

import { api, isSignedIn, refresh, unwrap } from "./api/client";
import { afterSignIn, safeReturnPath } from "./returnPath";
import { AppLayout } from "./pages/AppLayout";
import { AuditPage } from "./pages/AuditPage";
import { CollectionDetail, CollectionsPage } from "./pages/CollectionsPage";
import { ConsentPage } from "./pages/ConsentPage";
import { DashboardPage } from "./pages/DashboardPage";
import { DisputeDetail } from "./pages/DisputeDetail";
import { DisputesPage } from "./pages/DisputesPage";
import { InboxPage } from "./pages/InboxPage";
import { InvoicesPage } from "./pages/InvoicesPage";
import { LoginPage } from "./pages/LoginPage";
import { QueuePage } from "./pages/QueuePage";
import { InvitePage } from "./pages/InvitePage";
import { ResetPasswordPage } from "./pages/PasswordReset";
import { PlatformPage } from "./pages/PlatformPage";
import { SETTINGS_TABS, SettingsPage, type SettingsTab } from "./pages/SettingsPage";

export const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
});

/** Signed in, or able to become signed in from the refresh cookie (a page reload). Else the
 *  login page, which comes back to this page afterwards (`?next=`, Demo 4 finding 1). */
async function requireSession({ location }: { location: { href: string } }): Promise<void> {
  if (isSignedIn() || (await refresh())) return;
  // eslint-disable-next-line @typescript-eslint/only-throw-error -- the router's redirect API
  throw redirect({ to: "/login", search: { next: safeReturnPath(location.href) } });
}

function LoginRoute() {
  const router = useRouter();
  const { sso_error, next } = login.useSearch();
  return (
    <LoginPage
      ssoError={sso_error}
      next={next}
      onSignedIn={() => {
        void router.navigate({ href: afterSignIn(next) });
      }}
    />
  );
}

/** 4.6: the first page after login. Controllers and tenant admins land on the dashboard;
 *  analysts and viewers keep the review queue (their work list). */
export const DASHBOARD_FIRST: readonly string[] = ["controller", "tenant_admin"];

export async function landingPage(): Promise<"/dashboard" | "/queue"> {
  try {
    const me = await queryClient.query({
      queryKey: ["me"],
      queryFn: async () => unwrap(await api.GET("/api/v1/me")),
      staleTime: 5 * 60_000,
    });
    return DASHBOARD_FIRST.includes(me.role) ? "/dashboard" : "/queue";
  } catch {
    return "/queue";
  }
}

const root = createRootRoute({ component: Outlet });
const login = createRoute({
  getParentRoute: () => root,
  path: "/login",
  component: LoginRoute,
  // The SSO callback comes back here with ?sso_error=<code> when a login didn't work (2.7);
  // `next` = the page to return to after sign-in, only if it is one of ours (Demo 4 #1).
  validateSearch: (search: Record<string, unknown>): { sso_error?: string; next?: string } => ({
    sso_error: typeof search.sso_error === "string" ? search.sso_error : undefined,
    next: safeReturnPath(search.next),
  }),
});
// 4.4: an MCP client (e.g. Claude Code) asks for access; the API sends the browser here.
function ConsentRoute() {
  const { request } = consent.useSearch();
  return <ConsentPage request={request} />;
}
const consent = createRoute({
  getParentRoute: () => root,
  path: "/oauth/consent",
  component: ConsentRoute,
  validateSearch: (search: Record<string, unknown>): { request: string } => ({
    request: typeof search.request === "string" ? search.request : "",
  }),
});
// 6.6c (ADR-043): an invitation link (/invite#token=…) and our staff's platform console.
function InviteRoute() {
  const router = useRouter();
  return (
    <InvitePage
      onJoined={() => {
        void router.navigate({ to: "/" });
      }}
    />
  );
}
const invite = createRoute({ getParentRoute: () => root, path: "/invite", component: InviteRoute });
const platform = createRoute({
  getParentRoute: () => root,
  path: "/platform",
  component: PlatformPage,
});
// 6.6d: a password-reset link (/reset-password#token=…, staff: /platform/reset-password#…).
function ResetRoute({ staff }: { staff: boolean }) {
  const router = useRouter();
  return (
    <ResetPasswordPage
      platform={staff}
      onSignIn={() => {
        void router.navigate({ to: staff ? "/platform" : "/login" });
      }}
    />
  );
}
const resetPassword = createRoute({
  getParentRoute: () => root,
  path: "/reset-password",
  component: () => <ResetRoute staff={false} />,
});
const platformResetPassword = createRoute({
  getParentRoute: () => root,
  path: "/platform/reset-password",
  component: () => <ResetRoute staff />,
});
const app = createRoute({
  getParentRoute: () => root,
  id: "app",
  beforeLoad: requireSession,
  component: AppLayout,
});
const home = createRoute({
  getParentRoute: () => app,
  path: "/",
  beforeLoad: async () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error -- the router's redirect API
    throw redirect({ to: await landingPage() });
  },
});

// 4.6: the AR dashboard; `?as_of=YYYY-MM-DD` shows it for an earlier day (the demo's date).
function DashboardRoute() {
  const router = useRouter();
  const { as_of } = dashboard.useSearch();
  return (
    <DashboardPage
      asOf={as_of}
      onNavigate={(to) => {
        void router.navigate({ href: to });
      }}
    />
  );
}
const dashboard = createRoute({
  getParentRoute: () => app,
  path: "/dashboard",
  component: DashboardRoute,
  validateSearch: (search: Record<string, unknown>): { as_of?: string } => ({
    as_of:
      typeof search.as_of === "string" && /^\d{4}-\d{2}-\d{2}$/.test(search.as_of)
        ? search.as_of
        : undefined,
  }),
});
const queue = createRoute({ getParentRoute: () => app, path: "/queue", component: QueuePage });
const queueLine = createRoute({
  getParentRoute: () => app,
  path: "/queue/$lineId",
  component: QueuePage,
});
// 4.6: the dashboard's links open the list filtered (`?status=open`, `?customer_id=…`).
function InvoicesRoute() {
  const { status, customer_id } = invoices.useSearch();
  return (
    <InvoicesPage
      key={`${status ?? ""}:${customer_id ?? ""}`}
      initialStatus={status}
      customerId={customer_id}
    />
  );
}
const INVOICE_STATUSES = ["open", "partially_paid", "paid"] as const;
const invoices = createRoute({
  getParentRoute: () => app,
  path: "/invoices",
  component: InvoicesRoute,
  validateSearch: (
    search: Record<string, unknown>,
  ): { status?: (typeof INVOICE_STATUSES)[number]; customer_id?: string } => ({
    status: INVOICE_STATUSES.find((x) => x === search.status),
    customer_id:
      typeof search.customer_id === "string" && /^[0-9a-f-]{36}$/i.test(search.customer_id)
        ? search.customer_id
        : undefined,
  }),
});

// 3.9: the disputes list, one dispute, and the "needs a person" inbox.
function DisputesRoute() {
  const router = useRouter();
  return (
    <DisputesPage
      onOpen={(disputeId) => {
        void router.navigate({ to: "/disputes/$disputeId", params: { disputeId } });
      }}
    />
  );
}
function DisputeRoute() {
  const router = useRouter();
  const { disputeId } = useParams({ from: "/app/disputes/$disputeId" });
  return (
    <div className="space-y-3">
      <button
        className="text-sm text-slate-700 underline"
        onClick={() => {
          void router.navigate({ to: "/disputes" });
        }}
      >
        ← All disputes
      </button>
      <DisputeDetail key={disputeId} disputeId={disputeId} />
    </div>
  );
}
function InboxRoute() {
  const router = useRouter();
  return (
    <InboxPage
      onOpenDispute={(disputeId) => {
        void router.navigate({ to: "/disputes/$disputeId", params: { disputeId } });
      }}
    />
  );
}
const disputes = createRoute({
  getParentRoute: () => app,
  path: "/disputes",
  component: DisputesRoute,
});
const dispute = createRoute({
  getParentRoute: () => app,
  path: "/disputes/$disputeId",
  component: DisputeRoute,
});
const inbox = createRoute({ getParentRoute: () => app, path: "/inbox", component: InboxRoute });

// 4.1: the collection cases and one case.
function CollectionsRoute() {
  const router = useRouter();
  return (
    <CollectionsPage
      onOpen={(caseId) => {
        void router.navigate({ to: "/collections/$caseId", params: { caseId } });
      }}
    />
  );
}
function CollectionRoute() {
  const router = useRouter();
  const { caseId } = useParams({ from: "/app/collections/$caseId" });
  return (
    <div className="space-y-3">
      <button
        className="text-sm text-slate-700 underline"
        onClick={() => {
          void router.navigate({ to: "/collections" });
        }}
      >
        ← All collection cases
      </button>
      <CollectionDetail key={caseId} caseId={caseId} />
    </div>
  );
}
const collections = createRoute({
  getParentRoute: () => app,
  path: "/collections",
  component: CollectionsRoute,
});
const collection = createRoute({
  getParentRoute: () => app,
  path: "/collections/$caseId",
  component: CollectionRoute,
});

const audit = createRoute({ getParentRoute: () => app, path: "/audit", component: AuditPage });
/** Which Settings tab a URL opens: ?tab=<id> (6.6c, the getting-started links); Google's
 *  redirect after connecting Gmail (?gmail=…) opens Mailbox; else Users. */
export function settingsTabFor(search: string): SettingsTab {
  const q = new URLSearchParams(search);
  if (q.has("gmail")) return "mailbox";
  const wanted = q.get("tab");
  return SETTINGS_TABS.find((t) => t === wanted) ?? "users";
}
// 3.7b: one Settings screen with tabs; the 2.4d address opens it on Bank accounts.
const settings = createRoute({
  getParentRoute: () => app,
  path: "/settings",
  component: () => <SettingsPage initialTab={settingsTabFor(globalThis.location.search)} />,
});
const bankAccounts = createRoute({
  getParentRoute: () => app,
  path: "/settings/bank-accounts",
  component: () => <SettingsPage initialTab="bank" />,
});

export const router = createRouter({
  routeTree: root.addChildren([
    login,
    consent,
    invite,
    platform,
    resetPassword,
    platformResetPassword,
    app.addChildren([
      home,
      dashboard,
      queue,
      queueLine,
      invoices,
      disputes,
      dispute,
      inbox,
      collections,
      collection,
      audit,
      settings,
      bankAccounts,
    ]),
  ]),
  context: {},
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
