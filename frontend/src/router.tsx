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

import { isSignedIn, refresh } from "./api/client";
import { AppLayout } from "./pages/AppLayout";
import { AuditPage } from "./pages/AuditPage";
import { CollectionDetail, CollectionsPage } from "./pages/CollectionsPage";
import { ConsentPage } from "./pages/ConsentPage";
import { DisputeDetail } from "./pages/DisputeDetail";
import { DisputesPage } from "./pages/DisputesPage";
import { InboxPage } from "./pages/InboxPage";
import { InvoicesPage } from "./pages/InvoicesPage";
import { LoginPage } from "./pages/LoginPage";
import { QueuePage } from "./pages/QueuePage";
import { SettingsPage } from "./pages/SettingsPage";

export const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
});

/** Signed in, or able to become signed in from the refresh cookie (a page reload). */
async function requireSession(): Promise<void> {
  if (isSignedIn() || (await refresh())) return;
  // eslint-disable-next-line @typescript-eslint/only-throw-error -- the router's redirect API
  throw redirect({ to: "/login" });
}

function LoginRoute() {
  const router = useRouter();
  const { sso_error } = login.useSearch();
  return (
    <LoginPage
      ssoError={sso_error}
      onSignedIn={() => {
        void router.navigate({ to: "/queue" });
      }}
    />
  );
}

const root = createRootRoute({ component: Outlet });
const login = createRoute({
  getParentRoute: () => root,
  path: "/login",
  component: LoginRoute,
  // The SSO callback comes back here with ?sso_error=<code> when a login didn't work (2.7).
  validateSearch: (search: Record<string, unknown>): { sso_error?: string } => ({
    sso_error: typeof search.sso_error === "string" ? search.sso_error : undefined,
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
const app = createRoute({
  getParentRoute: () => root,
  id: "app",
  beforeLoad: requireSession,
  component: AppLayout,
});
const home = createRoute({
  getParentRoute: () => app,
  path: "/",
  beforeLoad: () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error -- the router's redirect API
    throw redirect({ to: "/queue" });
  },
});
const queue = createRoute({ getParentRoute: () => app, path: "/queue", component: QueuePage });
const queueLine = createRoute({
  getParentRoute: () => app,
  path: "/queue/$lineId",
  component: QueuePage,
});
const invoices = createRoute({
  getParentRoute: () => app,
  path: "/invoices",
  component: InvoicesPage,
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
// 3.7b: one Settings screen with four tabs; the 2.4d address opens it on Bank accounts.
const settings = createRoute({
  getParentRoute: () => app,
  path: "/settings",
  component: () => <SettingsPage />,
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
    app.addChildren([
      home,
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
