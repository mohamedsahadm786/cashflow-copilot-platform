/**
 * Password reset on screen (6.6d), against a fake backend: "Forgot password?" on the tenant
 * sign-in and on /platform (one message, whatever the account), the reset page (the token
 * read from the fragment and removed, the password rules, a dead link in words, "Password
 * changed" with no sign-in), Settings → Users → "Send reset link" (the link never shown), and
 * the platform console's e-mail sender (status, connect, what Google's answer meant).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { setAccessToken } from "../api/client";
import { setStaffToken } from "../api/platform";
import { LoginPage } from "../pages/LoginPage";
import { ResetPasswordPage } from "../pages/PasswordReset";
import { MAILBOX_RESULTS, PlatformPage } from "../pages/PlatformPage";
import { SettingsPage } from "../pages/SettingsPage";
import { afterSessionEnded } from "../returnPath";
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

const TOKEN = "r".repeat(43);
const ORIGIN = globalThis.location.origin;

/** The console reads `?mailbox=` and leaves for Google with `location.assign`. */
function stubLocation(search: string) {
  const assign = vi.fn();
  vi.stubGlobal("location", { origin: ORIGIN, pathname: "/platform", hash: "", search, assign });
  return assign;
}
const GENERIC =
  "If this e-mail has an account, we've sent a link to reset its password. It works once, for 30 minutes. Check your inbox (and spam).";
const MAILBOX = {
  mailer: "gmail",
  available: true,
  redirect_uri: "https://app.example/api/v1/platform/mailbox/callback",
  connected: true,
  address: "sender@gmail.example",
  connected_at: "2026-12-18T08:00:00Z",
  sent_today: 3,
  daily_cap: 400,
  last_error: null,
};

describe("forgot password", () => {
  it("asks with the company code and shows one message whatever the account", async () => {
    const { calls } = fakeApi({
      "POST /api/v1/password-reset/request": { status: 202, body: { message: GENERIC } },
    });
    wrap(<LoginPage onSignedIn={vi.fn()} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Company code"), "rimalcrest");
    await user.type(screen.getByLabelText("Email"), "hana@harbor.example");
    await user.click(screen.getByRole("button", { name: "Forgot password?" }));
    // The company code and e-mail typed on the sign-in form come along.
    expect(screen.getByLabelText("Company code")).toHaveValue("rimalcrest");
    expect(screen.getByLabelText("Email")).toHaveValue("hana@harbor.example");
    await user.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/If this e-mail has an account/);
    expect(calls[0]?.body).toEqual({ tenant: "rimalcrest", email: "hana@harbor.example" });
    await user.click(screen.getByRole("button", { name: "Back to sign in" }));
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("says when too many requests came from here", async () => {
    fakeApi({
      "POST /api/v1/password-reset/request": problem(429, "rate-limited", "Too many requests"),
    });
    wrap(<LoginPage onSignedIn={vi.fn()} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Forgot password?" }));
    await user.type(screen.getByLabelText("Company code"), "rimalcrest");
    await user.type(screen.getByLabelText("Email"), "x@harbor.example");
    await user.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests");
  });

  it("works for staff on /platform, without a company code", async () => {
    const { calls } = fakeApi({
      "POST /api/v1/platform/auth/refresh": { status: 401, body: {} },
      "GET /api/v1/platform/status": { body: { needs_setup: false } },
      "POST /api/v1/platform/password-reset/request": { status: 202, body: { message: GENERIC } },
    });
    wrap(<PlatformPage />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Forgot password?" }));
    expect(screen.queryByLabelText("Company code")).toBeNull();
    await user.type(screen.getByLabelText("Email"), "ops@cashflow.example");
    await user.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/If this e-mail has an account/);
    const sent = calls.find((c) => c.path === "/api/v1/platform/password-reset/request");
    expect(sent?.body).toEqual({ email: "ops@cashflow.example" });
  });
});

describe("the reset page", () => {
  it("sets a new password, then sends you to sign in", async () => {
    const replace = vi.spyOn(globalThis.history, "replaceState");
    const { calls } = fakeApi({
      "POST /api/v1/password-reset/inspect": {
        body: { email: "hana@harbor.example", where: "Harborline" },
      },
      "POST /api/v1/password-reset/complete": { body: { done: true } },
    });
    const signIn = vi.fn();
    wrap(<ResetPasswordPage hash={`#token=${TOKEN}`} onSignIn={signIn} />);
    expect(replace).toHaveBeenCalled(); // the token leaves the address bar at once
    expect(await screen.findByText("hana@harbor.example")).toBeInTheDocument();
    const user = userEvent.setup();
    const save = screen.getByRole("button", { name: "Set the new password" });
    await user.type(screen.getByLabelText("New password"), "short");
    expect(screen.getByText("At least 15 characters.")).toBeInTheDocument();
    expect(save).toBeDisabled();
    await user.clear(screen.getByLabelText("New password"));
    await user.type(screen.getByLabelText("New password"), "a-brand-new-password-1");
    await user.type(screen.getByLabelText("New password again"), "a-brand-new-password-2");
    expect(screen.getByText("The two passwords differ.")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("New password again"));
    await user.type(screen.getByLabelText("New password again"), "a-brand-new-password-1");
    await user.click(save);
    expect(await screen.findByText("Password changed")).toBeInTheDocument();
    const done = calls.find((c) => c.path === "/api/v1/password-reset/complete");
    expect(done?.body).toEqual({ token: TOKEN, password: "a-brand-new-password-1" });
    await user.click(screen.getByRole("button", { name: "Go to sign in" }));
    expect(signIn).toHaveBeenCalled();
  });

  it("says plainly when a link can't be used", async () => {
    fakeApi({
      "POST /api/v1/platform/password-reset/inspect": problem(
        410,
        "reset-invalid",
        "This reset link can't be used",
        "It may have expired (30 minutes), been used, or been replaced by a newer one.",
      ),
    });
    wrap(<ResetPasswordPage platform hash={`#token=${TOKEN}`} onSignIn={vi.fn()} />);
    expect(await screen.findByText(/expired \(30 minutes\)/)).toBeInTheDocument();
  });

  it("refuses an incomplete link without asking the server", () => {
    const { calls } = fakeApi({});
    wrap(<ResetPasswordPage hash="#token=short" onSignIn={vi.fn()} />);
    expect(screen.getByRole("alert")).toHaveTextContent("The link is incomplete");
    expect(calls).toEqual([]);
  });

  it("is left alone when a session ends", () => {
    expect(afterSessionEnded("/reset-password")).toBeNull();
    expect(afterSessionEnded("/platform/reset-password")).toBeNull();
  });
});

describe("Settings → Users → Send reset link", () => {
  it("e-mails the link and never shows it", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": {
        body: {
          user_id: "66666666-6666-4666-8666-666666666666",
          tenant_id: "77777777-7777-4777-8777-777777777777",
          tenant_slug: "harborline",
          tenant_name: "Harborline",
          email: "hana@harbor.example",
          display_name: "Hana",
          role: "tenant_admin",
          approval_limits: [],
        },
      },
      "GET /api/v1/users": {
        body: {
          roles: ["tenant_admin", "analyst"],
          users: [
            {
              user_id: "88888888-8888-4888-8888-888888888888",
              email: "priya@harbor.example",
              display_name: "Priya",
              role: "analyst",
              status: "locked",
              last_login_at: null,
              invite_expires_at: null,
              is_me: false,
            },
          ],
        },
      },
      "POST /api/v1/users/88888888-8888-4888-8888-888888888888/send-reset-link": {
        body: { mail_sent: true, kind: "reset" },
      },
    });
    wrap(<SettingsPage initialTab="users" />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Send reset link" }));
    expect(
      await screen.findByText(/A reset link was e-mailed to priya@harbor.example/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/#token=/)).toBeNull();
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("/send-reset-link"))).toBe(true);
    });
  });
});

describe("platform console: e-mail sender", () => {
  it("shows who it sends as and what Google's answer meant", async () => {
    setStaffToken("staff");
    stubLocation("?mailbox=refused&reason=scope");
    fakeApi({
      "GET /api/v1/platform/status": { body: { needs_setup: false } },
      "GET /api/v1/platform/tenants": { body: { companies: [], currencies: ["AED"] } },
      "GET /api/v1/platform/staff": { status: 403, body: {} },
      "GET /api/v1/platform/mailbox": { body: MAILBOX },
    });
    wrap(<PlatformPage />);
    expect(await screen.findByText("sender@gmail.example")).toBeInTheDocument();
    expect(screen.getByText(/3 of 400 today/)).toBeInTheDocument();
    expect(screen.getByText(/Google's answer was refused/)).toHaveTextContent("(scope)");
    expect(MAILBOX_RESULTS.refused).toMatch(/Nothing was stored/);
    expect(screen.getByText(MAILBOX.redirect_uri)).toBeInTheDocument();
  });

  it("starts the Google consent", async () => {
    setStaffToken("staff");
    const assign = stubLocation("");
    fakeApi({
      "GET /api/v1/platform/status": { body: { needs_setup: false } },
      "GET /api/v1/platform/tenants": { body: { companies: [], currencies: ["AED"] } },
      "GET /api/v1/platform/staff": { status: 403, body: {} },
      "GET /api/v1/platform/mailbox": {
        body: { ...MAILBOX, connected: false, address: null, mailer: "none" },
      },
      "POST /api/v1/platform/mailbox/start": {
        body: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" },
      },
    });
    wrap(<PlatformPage />);
    const user = userEvent.setup();
    expect(await screen.findByText(/PLATFORM_MAILER is "none"/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Connect with Google" }));
    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1");
    });
  });
});
