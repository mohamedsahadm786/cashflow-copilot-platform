/**
 * Settings → Mailbox (6.6): connecting the AR mailbox to Gmail from the app (the cloud has no
 * laptop listener). Against a fake backend: the connected mailboxes and whether each sends;
 * "Connect with Google" posts the address and goes to the URL the API returns; the result of
 * Google's redirect (/settings?gmail=…) in words; no client configured → no form.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { SettingsPage, gmailResult } from "../pages/SettingsPage";
import { fakeApi } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const ADMIN: Schemas["MeResponse"] = {
  user_id: "66666666-6666-4666-8666-666666666666",
  tenant_id: "77777777-7777-4777-8777-777777777777",
  tenant_slug: "rimalcrest",
  tenant_name: "Rimalcrest Distribution LLC",
  email: "admin@rimalcrest-distribution.example.com",
  display_name: "admin",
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

const TOPIC = "projects/cashflow-demo/topics/gmail-push";
const MAILBOXES: Schemas["MailboxesOut"] = {
  available: true,
  redirect_uri: "https://d111111abcdef8.cloudfront.net/api/v1/connections/gmail/callback",
  default_topic: TOPIC,
  mailboxes: [
    { mailbox: "ar@example.com", status: "active", real: true, can_send: true, last_error: null },
  ],
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("mailbox", () => {
  it("says what Google's redirect meant", () => {
    expect(gmailResult("")).toBeNull();
    expect(gmailResult("?gmail=connected&send=yes&schedules=ok")).toEqual({
      ok: true,
      text: "Mailbox connected. It reads new mail and sends approved replies.",
    });
    expect(gmailResult("?gmail=reconnected&send=no&schedules=pending")?.text).toContain(
      "approved replies wait for a person",
    );
    expect(gmailResult("?gmail=refused&reason=wrong_account")).toEqual({
      ok: false,
      text: "You signed in to Google with another account. Sign in as the mailbox itself.",
    });
    expect(gmailResult("?gmail=expired")?.ok).toBe(false);
  });

  it("lists the mailboxes and starts Google's consent for a new one", async () => {
    const assign = vi.fn();
    const { origin, href } = globalThis.location;
    vi.stubGlobal("location", { origin, href, search: "", assign });
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/connections/gmail": { body: MAILBOXES },
      "POST /api/v1/connections/gmail/start": {
        body: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" },
      },
    });
    wrap(<SettingsPage initialTab="mailbox" />);
    expect(await screen.findByText("ar@example.com")).toBeInTheDocument();
    // P1-04: the platform has a topic, so the customer sees neither it nor the redirect address.
    expect(screen.queryByLabelText("Pub/Sub topic")).toBeNull();
    expect(screen.queryByText(/redirect address/)).toBeNull();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Mailbox address"), "ar@rimalcrest.com");
    await user.click(screen.getByRole("button", { name: "Connect with Google" }));
    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1");
    });
    const post = calls.find((c) => c.method === "POST");
    expect(post?.body).toEqual({ mailbox: "ar@rimalcrest.com", topic: null });
  });

  it("asks for the topic only when the platform has none (a developer's setup)", async () => {
    const { origin, href } = globalThis.location;
    vi.stubGlobal("location", { origin, href, search: "", assign: vi.fn() });
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/connections/gmail": { body: { ...MAILBOXES, default_topic: null } },
      "POST /api/v1/connections/gmail/start": {
        body: { authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" },
      },
    });
    wrap(<SettingsPage initialTab="mailbox" />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Pub/Sub topic"), TOPIC);
    expect(screen.getByText(/redirect address/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Mailbox address"), "ar@rimalcrest.com");
    await user.click(screen.getByRole("button", { name: "Connect with Google" }));
    await waitFor(() => {
      expect(calls.find((c) => c.method === "POST")?.body).toEqual({
        mailbox: "ar@rimalcrest.com",
        topic: TOPIC,
      });
    });
  });

  it("shows no form when the app has no Google client", async () => {
    fakeApi({
      "GET /api/v1/me": { body: ADMIN },
      "GET /api/v1/connections/gmail": { body: { ...MAILBOXES, available: false, mailboxes: [] } },
    });
    wrap(<SettingsPage initialTab="mailbox" />);
    expect(await screen.findByText(/no Google OAuth client configured/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect with Google" })).toBeNull();
  });
});
