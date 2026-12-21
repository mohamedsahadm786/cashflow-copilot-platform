/**
 * Onboarding on screen (6.6c, ADR-043), against a fake backend: the platform console (setup,
 * sign-in, create a company, the one-time link when no e-mail went out), the invitation page
 * (the token read from the fragment, the password rules, SSO choices), Settings → Users,
 * Connections (Odoo test with a named failure; the key never shown again) and AI apps, and the
 * dashboard's getting-started checklist.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { setAccessToken, type Schemas } from "../api/client";
import { setStaffToken } from "../api/platform";
import { InvitePage, tokenFromHash } from "../pages/InvitePage";
import { PlatformPage, slugError, slugOf } from "../pages/PlatformPage";
import { GettingStarted } from "../pages/SettingsAdmin";
import { SettingsPage } from "../pages/SettingsPage";
import { afterSessionEnded } from "../returnPath";
import { settingsTabFor } from "../router";
import { fakeApi, problem } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
  setStaffToken(null);
});

const TOKEN = "t".repeat(43);
const WRONG_KEY = "k".repeat(12); // a placeholder, not a key
const INVITE: Schemas["InviteOut"] = {
  user_id: "11111111-1111-4111-8111-111111111111",
  email: "hana@harbor.example",
  role: "tenant_admin",
  expires_at: "2026-12-21T09:00:00Z",
  mail_sent: false,
  invite_link: `https://app.example/invite#token=${TOKEN}`,
};

const ADMIN: Schemas["MeResponse"] = {
  user_id: "66666666-6666-4666-8666-666666666666",
  tenant_id: "77777777-7777-4777-8777-777777777777",
  tenant_slug: "harborline",
  tenant_name: "Harborline Trading LLC",
  email: "hana@harbor.example",
  display_name: "Hana",
  role: "tenant_admin",
  approval_limits: [],
  permissions: [
    "approve",
    "manage_tenant",
    "read_audit",
    "read_data",
    "read_limits",
    "release_sales_hold",
  ],
};

describe("helpers", () => {
  it("reads only a well-formed token from the fragment", () => {
    expect(tokenFromHash(`#token=${TOKEN}`)).toBe(TOKEN);
    expect(tokenFromHash("#token=short")).toBeNull();
    expect(tokenFromHash(`#token=${TOKEN}&x=1`)).toBeNull();
    expect(tokenFromHash("")).toBeNull();
  });

  it("makes and checks company codes like the API", () => {
    expect(slugOf("Harborline Trading LLC")).toBe("harborline-trading-llc");
    expect(slugError("harborline")).toBeNull();
    expect(slugError("h")).not.toBeNull();
    expect(slugError("har--bor")).not.toBeNull();
  });

  it("opens the Settings tab the URL names, Users by default", () => {
    expect(settingsTabFor("?tab=connections")).toBe("connections");
    expect(settingsTabFor("?gmail=connected")).toBe("mailbox");
    expect(settingsTabFor("?tab=nonsense")).toBe("users");
    expect(settingsTabFor("")).toBe("users");
  });

  it("leaves the invitation page and the platform console alone when a session ends", () => {
    expect(afterSessionEnded("/invite")).toBeNull();
    expect(afterSessionEnded("/platform")).toBeNull();
  });
});

describe("platform console", () => {
  it("offers the one-time setup while no platform admin exists", async () => {
    const { calls } = fakeApi({
      "POST /api/v1/platform/auth/refresh": { status: 401, body: {} },
      "GET /api/v1/platform/status": { body: { needs_setup: true } },
      "POST /api/v1/platform/setup": {
        status: 201,
        body: {
          created: true,
          challenge: { mfa_token: "pending", next_step: "enrol", expires_in: 300 },
        },
      },
    });
    wrap(<PlatformPage />);
    const user = userEvent.setup();
    const token = await screen.findByLabelText("Setup token");
    // P1-06: never auto-filled with a saved password.
    expect(token).toHaveAttribute("autocomplete", "one-time-code");
    expect(screen.getByLabelText("Password (15+ characters)")).toHaveAttribute(
      "autocomplete",
      "new-password",
    );
    await user.type(token, "x".repeat(40));
    await user.type(screen.getByLabelText("Your name"), "Ops");
    await user.type(screen.getByLabelText("Your e-mail"), "ops@cashflow.example");
    await user.type(screen.getByLabelText("Password (15+ characters)"), "a-long-password-123");
    await user.click(screen.getByRole("button", { name: "Create the platform admin" }));
    await waitFor(() => {
      expect(calls.some((c) => c.path === "/api/v1/platform/setup")).toBe(true);
    });
    // P3-22a: no session yet: the first admin sets up the authenticator app next.
    expect(
      await screen.findByRole("heading", { name: "Set up your authenticator app" }),
    ).toBeInTheDocument();
  });

  it("creates a company and shows the one-time link when no e-mail was sent", async () => {
    setStaffToken("staff");
    const { calls } = fakeApi({
      "GET /api/v1/platform/status": { body: { needs_setup: false } },
      "GET /api/v1/platform/tenants": { body: { companies: [], currencies: ["AED", "USD"] } },
      "GET /api/v1/platform/staff": { status: 403, body: {} },
      "POST /api/v1/platform/tenants": {
        status: 201,
        body: {
          tenant_id: "22222222-2222-4222-8222-222222222222",
          slug: "harborline-trading-llc",
          name: "Harborline Trading LLC",
          schedules: "ok",
          invite: INVITE,
        },
      },
    });
    wrap(<PlatformPage />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Company name"), "Harborline Trading LLC");
    expect(screen.getByLabelText("Company code")).toHaveValue("harborline-trading-llc");
    await user.selectOptions(screen.getByLabelText("Data residency"), "uae_managed");
    await user.type(screen.getByLabelText("First admin's name"), "Hana");
    await user.type(screen.getByLabelText("First admin's e-mail"), "hana@harbor.example");
    await user.click(screen.getByRole("button", { name: "Create company" }));
    expect(await screen.findByText(/No e-mail was sent/)).toBeInTheDocument();
    expect(screen.getByLabelText("Invitation link")).toHaveValue(INVITE.invite_link);
    const post = calls.find((c) => c.method === "POST" && c.path === "/api/v1/platform/tenants");
    expect(post?.body).toEqual({
      name: "Harborline Trading LLC",
      slug: "harborline-trading-llc",
      base_currency: "AED",
      residency_tier: "uae_managed",
      admin_name: "Hana",
      admin_email: "hana@harbor.example",
    });
    expect(post?.headers.get("Authorization")).toBe("Bearer staff");
  });
});

describe("invitation", () => {
  it("joins with a password and signs in", async () => {
    const { calls } = fakeApi({
      "POST /api/v1/invites/inspect": {
        body: {
          company_name: "Harborline Trading LLC",
          company_slug: "harborline",
          email: "hana@harbor.example",
          display_name: "Hana",
          role: "tenant_admin",
          expires_at: "2026-12-21T09:00:00Z",
          sso: [{ provider: "entra", start_url: "/api/v1/auth/sso/entra/start?tenant=harborline" }],
        },
      },
      "POST /api/v1/invites/accept": {
        body: { access_token: "a", token_type: "Bearer", expires_in: 900 },
      },
    });
    const joined = vi.fn();
    const go = vi.fn();
    wrap(<InvitePage hash={`#token=${TOKEN}`} onJoined={joined} go={go} />);
    expect(await screen.findByText("Join Harborline Trading LLC")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Sign in with Microsoft" }));
    expect(go).toHaveBeenCalledWith("/api/v1/auth/sso/entra/start?tenant=harborline");
    await user.type(screen.getByLabelText("Password"), "short");
    expect(screen.getByText("At least 15 characters.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set password and sign in" })).toBeDisabled();
    await user.clear(screen.getByLabelText("Password"));
    await user.type(screen.getByLabelText("Password"), "a-long-password-123");
    await user.type(screen.getByLabelText("Password again"), "a-long-password-123");
    await user.click(screen.getByRole("button", { name: "Set password and sign in" }));
    await waitFor(() => {
      expect(joined).toHaveBeenCalled();
    });
    expect(calls.find((c) => c.path === "/api/v1/invites/accept")?.body).toEqual({
      token: TOKEN,
      password: "a-long-password-123",
    });
  });

  it("says plainly when a link can't be used", async () => {
    fakeApi({
      "POST /api/v1/invites/inspect": problem(
        410,
        "invite-invalid",
        "This invitation link can't be used",
        "It may have expired, been used or been withdrawn. Ask your admin for a new one.",
      ),
    });
    wrap(<InvitePage hash={`#token=${TOKEN}`} onJoined={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toMatch(/expired, been used/);
  });
});

describe("settings: users, connections, AI apps", () => {
  const USERS: Schemas["UsersOut"] = {
    roles: ["tenant_admin", "controller", "analyst", "viewer"],
    users: [
      {
        user_id: "66666666-6666-4666-8666-666666666666",
        email: "hana@harbor.example",
        display_name: "Hana",
        role: "tenant_admin",
        status: "active",
        last_login_at: "2026-12-18T08:00:00Z",
        invite_expires_at: null,
        is_me: true,
      },
      {
        user_id: "88888888-8888-4888-8888-888888888888",
        email: "omar@harbor.example",
        display_name: "Omar",
        role: "controller",
        status: "invited",
        last_login_at: null,
        invite_expires_at: "2026-12-21T09:00:00Z",
        is_me: false,
      },
    ],
  };

  it("lists people, invites someone and shows the link to hand over", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/users": { body: USERS },
      "POST /api/v1/users/invite": {
        status: 201,
        body: { ...INVITE, email: "noura@harbor.example", role: "analyst" },
      },
    });
    wrap(<SettingsPage initialTab="users" />);
    expect(await screen.findByText("omar@harbor.example")).toBeInTheDocument();
    expect(screen.getByText("Invited")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resend invitation" })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Invite e-mail"), "noura@harbor.example");
    await user.click(screen.getByRole("button", { name: "Invite" }));
    expect(await screen.findByLabelText("Invitation link")).toHaveValue(INVITE.invite_link);
    expect(calls.find((c) => c.path === "/api/v1/users/invite")?.body).toEqual({
      email: "noura@harbor.example",
      role: "analyst",
      display_name: null,
    });
  });

  it("shows the last-admin refusal in words", async () => {
    fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/users": { body: USERS },
      "PATCH /api/v1/users/66666666-6666-4666-8666-666666666666": problem(
        409,
        "last-admin",
        "The company needs at least one active tenant admin",
        "Make someone else a tenant admin first.",
      ),
    });
    wrap(<SettingsPage initialTab="users" />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Deactivate" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Make someone else/);
  });

  it("tests Odoo, names the failure, and never shows the key again", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/connections": { body: { connections: [], odoo_http_allowed: false } },
      "GET /api/v1/connections/sso": {
        body: {
          redirect_uri: "https://app.example/api/v1/auth/sso/callback",
          available: { entra: false, google: false },
          configs: [],
        },
      },
      "POST /api/v1/connections/odoo/test": {
        body: {
          ok: false,
          code: "bad_key",
          message:
            "Odoo refused the API key. Create a new key for the integration user and paste it.",
          connected_as: null,
        },
      },
    });
    wrap(<SettingsPage initialTab="connections" />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Odoo URL"), "https://erp.harbor.example");
    await user.type(screen.getByLabelText("Odoo database"), "harbor");
    // P1-05 / P1-06: the steps are in the app (not our runbook); secrets aren't auto-filled.
    expect(screen.getAllByText("How to get these values").length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText(/docs\/runbooks/)).toBeNull();
    expect(screen.getByLabelText("Odoo API key")).toHaveAttribute("autocomplete", "new-password");
    expect(screen.getByLabelText("Salesforce consumer secret")).toHaveAttribute(
      "autocomplete",
      "new-password",
    );
    await user.type(screen.getByLabelText("Odoo API key"), WRONG_KEY);
    const odoo = screen.getByRole("form", { name: "Odoo connection" });
    await user.click(within(odoo).getByRole("button", { name: "Test connection" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/refused the API key/);
    expect(screen.getByText(/must start with https/)).toBeInTheDocument();
    expect(screen.getByText(/auth\/sso\/callback/)).toBeInTheDocument();
    const test = calls.find((c) => c.path === "/api/v1/connections/odoo/test");
    expect(test?.body).toEqual({
      url: "https://erp.harbor.example",
      database: "harbor",
      api_key: WRONG_KEY,
    });
  });

  it("switches an AI app off", async () => {
    const apps = (claude: boolean): Schemas["AiApps"] => ({
      apps: [
        { app: "claude-code", name: "Claude Code", allowed: claude, live_grants: claude ? 1 : 0 },
        { app: "chatgpt", name: "ChatGPT", allowed: true, live_grants: 0 },
      ],
    });
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/settings/ai-apps": { body: apps(true) },
      "PUT /api/v1/settings/ai-apps": { body: apps(false) },
    });
    wrap(<SettingsPage initialTab="aiapps" />);
    const user = userEvent.setup();
    expect(await screen.findByText("1 person connected")).toBeInTheDocument();
    await user.click(screen.getByLabelText("Claude Code"));
    await waitFor(() => {
      expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ allowed: ["chatgpt"] });
    });
    await waitFor(() => {
      expect(screen.getByLabelText("Claude Code")).not.toBeChecked();
    });
  });
});

describe("getting started", () => {
  it("lists what is left and opens the right Settings tab", async () => {
    fakeApi({
      "GET /api/v1/onboarding/checklist": {
        body: {
          show: true,
          items: [
            {
              key: "erp",
              label: "Connect your ERP (Odoo)",
              done: true,
              optional: false,
              tab: "connections",
            },
            {
              key: "bank_account",
              label: "Add your bank account",
              done: false,
              optional: false,
              tab: "bank",
            },
          ],
        },
      },
    });
    const navigate = vi.fn();
    wrap(<GettingStarted onNavigate={navigate} />);
    await userEvent.click(await screen.findByRole("button", { name: "Add your bank account" }));
    expect(navigate).toHaveBeenCalledWith("/settings?tab=bank");
    expect(screen.queryByRole("button", { name: "Connect your ERP (Odoo)" })).toBeNull();
  });

  it("stays hidden once the required steps are done", async () => {
    fakeApi({ "GET /api/v1/onboarding/checklist": { body: { show: false, items: [] } } });
    const { container } = wrap(<GettingStarted onNavigate={vi.fn()} />);
    await waitFor(() => {
      expect(container.textContent).toBe("");
    });
  });
});
