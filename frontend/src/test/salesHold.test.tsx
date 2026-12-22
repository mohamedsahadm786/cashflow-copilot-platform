/**
 * Sales holds on screen (phase 4.0), against a fake backend: the task in "Needs a person" with
 * its "Sales hold" tag and the Release button (a comment required; controllers and admins
 * only), the badge on the invoices, and the settings tab's two fields with their ranges.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { InboxPage } from "../pages/InboxPage";
import { InvoicesPage } from "../pages/InvoicesPage";
import { SettingsPage, windowError } from "../pages/SettingsPage";
import { ROLE_PERMISSIONS, fakeApi, problem } from "./fakeApi";

const HOLD = "11111111-1111-4111-8111-111111111111";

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

const tasks: Schemas["InboxTaskPage"] = {
  items: [
    {
      id: "22222222-2222-4222-8222-222222222222",
      kind: "sales_hold",
      title:
        "Sales hold: Abu Dhabi Hospitality Group has an open deal of AED 245,000.00 closing 26 Jan 2027 (confirm with Rania Haddad)",
      reason: "sales_hold",
      reason_detail: null,
      what_to_do: "Reminders to this customer are paused while the deal is open.",
      assignee_role: "controller",
      invoice_number: null,
      links: { sales_hold_id: HOLD, customer_id: "33333333-3333-4333-8333-333333333333" },
      created_at: "2026-11-29T08:00:00+04:00",
    },
  ],
  next_after: null,
};

const released: Schemas["SalesHoldOut"] = {
  id: HOLD,
  customer_id: "33333333-3333-4333-8333-333333333333",
  customer_name: "Abu Dhabi Hospitality Group",
  status: "released",
  opportunity_name: "Grand Corniche hotel refit: bulk supply",
  amount: "245000.00",
  currency: "AED",
  close_date: "2027-01-26",
  owner_name: "Rania Haddad",
  opened_at: "2026-11-29T08:00:00+04:00",
  released_at: "2026-11-29T09:00:00+04:00",
  release_reason: "by_person",
  released_by_name: "omar",
  comment: "Rania confirmed",
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("sales holds", () => {
  it("shows the hold task with its tag and lets a controller release it with a comment", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/inbox/emails": { body: { items: [], next_after: null } },
      "GET /api/v1/inbox/tasks": { body: tasks },
      "GET /api/v1/me": { body: me("controller") },
      [`POST /api/v1/sales-holds/${HOLD}/release`]: { body: released },
    });
    wrap(<InboxPage onOpenDispute={vi.fn()} />);
    expect(await screen.findByTestId("task-reason")).toHaveTextContent("Sales hold");
    expect(screen.getByText(/confirm with Rania Haddad/)).toBeInTheDocument();
    const button = await screen.findByRole("button", { name: "Release the hold" });
    expect(button).toBeDisabled(); // a comment first
    await userEvent.type(
      screen.getByLabelText("Why it can be released (what the account owner said)"),
      "  Rania confirmed  ",
    );
    await userEvent.click(button);
    expect(await screen.findByRole("status")).toHaveTextContent("Released");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ comment: "Rania confirmed" });
  });

  it("offers no Release button to an analyst", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/inbox/emails": { body: { items: [], next_after: null } },
      "GET /api/v1/inbox/tasks": { body: tasks },
      "GET /api/v1/me": { body: me("analyst") },
    });
    wrap(<InboxPage onOpenDispute={vi.fn()} />);
    expect(
      await screen.findByText("Only a controller or a tenant admin can release a sales hold."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Release the hold" })).not.toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("shows the server's refusal", async () => {
    fakeApi({
      "GET /api/v1/inbox/emails": { body: { items: [], next_after: null } },
      "GET /api/v1/inbox/tasks": { body: tasks },
      "GET /api/v1/me": { body: me("tenant_admin") },
      [`POST /api/v1/sales-holds/${HOLD}/release`]: problem(
        409,
        "hold-not-active",
        "This sales hold is already released",
      ),
    });
    wrap(<InboxPage onOpenDispute={vi.fn()} />);
    await userEvent.type(
      await screen.findByLabelText("Why it can be released (what the account owner said)"),
      "ok",
    );
    await userEvent.click(screen.getByRole("button", { name: "Release the hold" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already released");
  });

  it("marks the held customer's invoices", async () => {
    const row = {
      id: "44444444-4444-4444-8444-444444444444",
      number: "INV-2026-0040",
      customer_id: released.customer_id,
      customer_name: released.customer_name,
      issue_date: "2026-10-01",
      due_date: "2026-10-31",
      currency: "AED",
      total_amount: "1000.00",
      open_amount: "1000.00",
      status: "open" as const,
      paid_amount: "0.00",
      credited_amount: "0.00",
      settlement_status: "open",
      credit_notes: [],
      sales_hold: true,
    };
    fakeApi({
      "GET /api/v1/invoices": {
        body: {
          items: [
            row,
            {
              ...row,
              id: "5",
              number: "INV-2026-0041",
              customer_name: "Al Noor",
              sales_hold: false,
            },
          ],
          next_after: null,
        },
      },
    });
    wrap(<InvoicesPage />);
    expect(await screen.findAllByText("Sales hold")).toHaveLength(1);
  });

  it("sets the two values with their ranges", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/settings/sales-hold": { body: { min_amount: "100000.00", window_days: 90 } },
      "PUT /api/v1/settings/sales-hold": (call) => ({ body: call.body }),
    });
    wrap(<SettingsPage />);
    await userEvent.click(await screen.findByRole("tab", { name: "Sales hold" }));
    const amount = await screen.findByLabelText("Minimum deal (AED)");
    const days = screen.getByLabelText("Closing within (days, 1–365)");
    expect(amount).toHaveValue("100000.00");
    expect(days).toHaveValue("90");

    await userEvent.clear(amount);
    await userEvent.type(amount, "0");
    expect(screen.getByText("Must be more than 0")).toBeInTheDocument();
    await userEvent.clear(days);
    await userEvent.type(days, "366");
    expect(screen.getByText("A whole number of days from 1 to 365")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save sales hold" })).toBeDisabled();

    await userEvent.clear(amount);
    await userEvent.type(amount, "250,000");
    await userEvent.clear(days);
    await userEvent.type(days, "60");
    await userEvent.click(screen.getByRole("button", { name: "Save sales hold" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved");
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      min_amount: "250000",
      window_days: 60,
    });
  });

  it("checks the window the way the API does", () => {
    expect(windowError("1")).toBeNull();
    expect(windowError("365")).toBeNull();
    expect(windowError("0")).not.toBeNull();
    expect(windowError("366")).not.toBeNull();
    expect(windowError("1.5")).not.toBeNull();
  });
});
