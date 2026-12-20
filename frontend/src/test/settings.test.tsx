/**
 * The tenant settings tab (phase 3.7b), against a fake backend: only a tenant admin gets the
 * admin tabs (P2-11: other roles get Documents only); the forms check the approved ranges
 * before saving (the messages a person sees); a save sends the whole table; the self-promotion warning; dual approval and the email caps;
 * the server's refusal shown as it is.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { SettingsPage, amountError } from "../pages/SettingsPage";
import { ROLE_PERMISSIONS, fakeApi, problem } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function me(role: string): Schemas["MeResponse"] {
  return {
    user_id: "66666666-6666-4666-8666-666666666666",
    tenant_id: "77777777-7777-4777-8777-777777777777",
    tenant_slug: "rimalcrest",
    tenant_name: "Rimalcrest Distribution LLC",
    email: `${role}@rimalcrest-distribution.example.com`,
    display_name: role,
    role,
    approval_limits: [],
    permissions: ROLE_PERMISSIONS[role] ?? [],
  };
}

const DEFAULTS: Schemas["ApprovalLimitsOut"] = {
  limits: [
    { role: "analyst", action_type: "credit_note", max_amount: "5000.00" },
    { role: "analyst", action_type: "outbound_message", max_amount: null },
    { role: "analyst", action_type: "payment_allocation", max_amount: "25000.00" },
    { role: "controller", action_type: "credit_note", max_amount: "50000.00" },
    { role: "controller", action_type: "outbound_message", max_amount: null },
    { role: "controller", action_type: "payment_allocation", max_amount: "250000.00" },
  ],
  admin_can_approve: false,
  self_promotion: false,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("settings", () => {
  it("checks amounts the way the API does", () => {
    expect(amountError("")).toBeNull();
    expect(amountError("20,000")).toBeNull();
    expect(amountError("100000000.00")).toBeNull();
    expect(amountError("100000000.01")).toBe("At most AED 100,000,000");
    expect(amountError("0")).toBe("Must be more than 0");
    expect(amountError("1.234")).toBe("Use a number with at most 2 decimals");
    expect(amountError("-5")).toBe("Use a number with at most 2 decimals");
  });

  it("shows a controller only the Documents tab, and loads nothing else", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("controller") },
      "GET /api/v1/documents": { body: { items: [], indexing: false } },
      "GET /api/v1/customers": { body: { items: [] } },
    });
    wrap(<SettingsPage />);
    expect(await screen.findByRole("tab", { name: "Documents" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getAllByRole("tab")).toHaveLength(1);
    expect(screen.getByText(/are for tenant admins/)).toBeInTheDocument();
    await screen.findByText(/No contracts or policies yet/);
    expect(calls.map((c) => c.path).filter((p) => !p.startsWith("/api/v1/me"))).toEqual(
      expect.arrayContaining(["/api/v1/documents"]),
    );
    expect(calls.some((c) => c.path.includes("approval-limits"))).toBe(false);
  });

  it("validates a limit before saving, then sends the whole table", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/approval-limits": { body: DEFAULTS },
      "PUT /api/v1/approval-limits": (call) => ({
        body: { ...DEFAULTS, limits: (call.body as Schemas["LimitsBody"]).limits },
      }),
    });
    wrap(<SettingsPage />);
    const cell = await screen.findByLabelText("Analyst Payments limit");
    expect(cell).toHaveValue("25000.00");

    await userEvent.clear(cell);
    await userEvent.type(cell, "1.234");
    expect(screen.getByText("Use a number with at most 2 decimals")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save limits" })).toBeDisabled();

    await userEvent.clear(cell);
    await userEvent.type(cell, "100000001");
    expect(screen.getByText("At most AED 100,000,000")).toBeInTheDocument();

    await userEvent.clear(cell);
    await userEvent.type(cell, "20,000");
    await userEvent.click(screen.getByRole("checkbox", { name: "Controller may approve emails" }));
    await userEvent.click(screen.getByRole("button", { name: "Save limits" }));

    expect(await screen.findByRole("status")).toHaveTextContent("Saved");
    const put = calls.find((c) => c.method === "PUT");
    expect((put?.body as Schemas["LimitsBody"]).limits).toEqual([
      { role: "analyst", action_type: "payment_allocation", max_amount: "20000" },
      { role: "analyst", action_type: "credit_note", max_amount: "5000.00" },
      { role: "analyst", action_type: "outbound_message", max_amount: null },
      { role: "controller", action_type: "payment_allocation", max_amount: "250000.00" },
      { role: "controller", action_type: "credit_note", max_amount: "50000.00" },
    ]);
  });

  it("warns an admin who gives their own role a limit", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/approval-limits": { body: DEFAULTS },
      "PUT /api/v1/approval-limits": (call) => ({
        body: {
          limits: (call.body as Schemas["LimitsBody"]).limits,
          admin_can_approve: true,
          self_promotion: true,
        },
      }),
    });
    wrap(<SettingsPage />);
    await userEvent.type(await screen.findByLabelText("Tenant admin Payments limit"), "50000");
    expect(screen.queryByText(/you gave your own role/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save limits" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Warning: you gave your own role (tenant admin) an approval limit",
    );
  });

  it("sets dual approval for payments and refuses 0", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/settings/dual-approval": { body: { rules: [], strict: true } },
      "PUT /api/v1/settings/dual-approval": (call) => ({ body: call.body }),
    });
    wrap(<SettingsPage />);
    await userEvent.click(await screen.findByRole("tab", { name: "Dual approval" }));
    const payments = await screen.findByLabelText("Payments above (AED)");
    expect(screen.getAllByText("Off")).toHaveLength(2);

    await userEvent.type(payments, "0");
    expect(screen.getByText("Must be more than 0")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save dual approval" })).toBeDisabled();

    await userEvent.clear(payments);
    await userEvent.type(payments, "20000");
    expect(screen.getByText("Two people above AED 20,000.00")).toBeInTheDocument();
    // Strict is ON by default; the user switches it off.
    const strict = screen.getByLabelText("Both approvers must be within their own limit (strict)");
    expect(strict).toBeChecked();
    await userEvent.click(strict);
    expect(screen.getByText(/Off: above the amount, someone over their limit/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save dual approval" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved");
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      rules: [{ action_type: "payment_allocation", above_amount: "20000" }],
      strict: false,
    });
  });

  it("checks the email caps' ranges and shows the server's refusal", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/settings/email-caps": {
        body: { daily_contact_email_cap: 3, daily_email_cap: 500 },
      },
      "PUT /api/v1/settings/email-caps": problem(
        403,
        "forbidden",
        "Not allowed",
        "Your role (controller) can't do this (manage_tenant).",
      ),
    });
    wrap(<SettingsPage />);
    await userEvent.click(await screen.findByRole("tab", { name: "Email caps" }));
    const contact = await screen.findByLabelText("Emails to one contact per day (1–10)");
    expect(contact).toHaveValue("3");

    await userEvent.clear(contact);
    await userEvent.type(contact, "11");
    expect(screen.getByText("A whole number from 1 to 10")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save email caps" })).toBeDisabled();

    await userEvent.clear(contact);
    await userEvent.type(contact, "5");
    await userEvent.click(screen.getByRole("button", { name: "Save email caps" }));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("can't do this (manage_tenant)");
    });
  });

  it("opens on the bank accounts tab from the old address", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/bank-accounts": { body: { accounts: [] } },
    });
    wrap(<SettingsPage initialTab="bank" />);
    expect(await screen.findByText(/No account yet/)).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Bank accounts" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });
});
