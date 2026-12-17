/**
 * The AR dashboard on screen (phase 4.6), against a fake backend: the four tiles (DSO, total
 * AR, overdue AR, the auto-apply rate always with its counts), the as-of line, a definition
 * on each tile, the five aging bars with their amounts written out, the top-10 table, queue
 * health, every link pointing at the page that explains it, and who lands on the dashboard.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { DashboardPage, caseRows, countOf } from "../pages/DashboardPage";
import { landingPage, queryClient } from "../router";
import { fakeApi } from "./fakeApi";

afterEach(() => {
  vi.unstubAllGlobals();
  queryClient.clear();
});

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const c = (count: number, pct: string | null): Schemas["DashCount"] => ({ count, pct });

export const DASH: Schemas["DashboardOut"] = {
  as_of: "2026-11-10",
  currency: "AED",
  ar: {
    definition: "Total AR = open amounts of open invoices.",
    as_of: "2026-11-10",
    currency: "AED",
    total_open: "1250000.00",
    open_count: 70,
    overdue: "480000.50",
    overdue_count: 31,
  },
  dso: {
    definition: "DSO = (AR open ÷ invoiced in 90 days) x 90.",
    source: "https://corporatefinanceinstitute.com/resources/accounting/days-sales-outstanding/",
    as_of: "2026-11-10",
    currency: "AED",
    days: "45.0",
    reason: null,
    ar_open: "1250000.00",
    invoiced: "2500000.00",
    invoiced_count: 60,
    period_days: 90,
    window_from: "2026-08-13",
    window_to: "2026-11-10",
  },
  aging: {
    definition: "Open invoices by days past the due date.",
    as_of: "2026-11-10",
    currency: "AED",
    buckets: [
      { key: "current", label: "Current (not yet due)", amount: "769999.50", count: 39 },
      { key: "days_1_30", label: "1-30 days", amount: "200000.00", count: 15 },
      { key: "days_31_60", label: "31-60 days", amount: "150000.00", count: 9 },
      { key: "days_61_90", label: "61-90 days", amount: "100000.50", count: 5 },
      { key: "days_over_90", label: "90+ days", amount: "30000.00", count: 2 },
    ],
    total: "1250000.00",
    total_count: 70,
    top_overdue: [
      {
        customer_id: "44444444-4444-4444-8444-444444444444",
        code: "alnoormedical",
        name: "Al Noor Medical Supplies",
        overdue: "120000.00",
        overdue_count: 4,
        over_90: "30000.00",
        total_open: "150000.00",
      },
    ],
    other_currencies: [],
  },
  cash: {
    definition: "Customer credit lines with a value date in the 30 days.",
    label: "auto-apply rate (last 30 days)",
    as_of: "2026-11-10",
    window_from: "2026-10-12",
    window_to: "2026-11-10",
    total: 39,
    auto_applied_r1: c(12, "30.8"),
    auto_applied_other: c(0, "0.0"),
    approved_suggestion: c(0, "0.0"),
    matched_by_hand: c(0, "0.0"),
    waiting_review: c(17, "43.6"),
    unmatched: c(10, "25.6"),
    not_yet_matched: c(0, "0.0"),
    excluded_not_customer: 1,
    auto_apply_rate: "30.8",
    reason: null,
  },
  queues: {
    definition: "Live state: what waits for a person now.",
    as_of: "2026-11-10",
    now: "2026-11-10T08:00:00Z",
    waiting: [
      {
        kind: "payment_proposals",
        label: "Payment matches waiting for approval",
        count: 17,
        oldest_hours: 30,
      },
      {
        kind: "reminder_drafts",
        label: "Reminder drafts waiting for approval",
        count: 2,
        oldest_hours: 72,
      },
      {
        kind: "reply_drafts",
        label: "Dispute replies waiting for approval",
        count: 0,
        oldest_hours: null,
      },
      {
        kind: "disputes",
        label: "Dispute recommendations waiting for a decision",
        count: 3,
        oldest_hours: 5,
      },
      { kind: "emails", label: "Emails that need a person", count: 4, oldest_hours: 1 },
    ],
    tasks: [
      { kind: "unmatched_cash", reason: "unmatched_cash", count: 10, oldest_hours: 50 },
      { kind: "manual_action", reason: "collection_call_customer", count: 1, oldest_hours: 2 },
    ],
    tasks_total: 11,
    disputes: [
      { status: "resolved", count: 20 },
      { status: "recommended", count: 3 },
    ],
    collections: [
      { status: "active", step: 1, step_name: "friendly", paused_reason: null, count: 5 },
      { status: "active", step: 2, step_name: "firm", paused_reason: null, count: 2 },
      { status: "paused", step: 1, step_name: "friendly", paused_reason: "dispute", count: 3 },
    ],
    einvoice: {
      definition: "E-invoice submissions by status.",
      as_of: "2026-11-10",
      window_from: "2026-10-12",
      window_to: "2026-11-10",
      by_status: [
        { status: "accepted", count: 8 },
        { status: "rejected", count: 1 },
      ],
      total: 9,
    },
  },
};

describe("the dashboard", () => {
  it("shows the four tiles, the as-of date and a definition on each", async () => {
    fakeApi({ "GET /api/v1/dashboard": { body: DASH } });
    wrap(<DashboardPage onNavigate={() => undefined} />);
    expect(await screen.findByTestId("as-of")).toHaveTextContent("As of 10/11/2026");

    const dso = screen.getByTestId("tile-dso");
    expect(dso).toHaveTextContent("45.0 days");
    expect(dso).toHaveTextContent("60 invoices");
    expect(within(dso).getByText("Definition")).toBeInTheDocument();
    expect(dso).toHaveTextContent("DSO = (AR open ÷ invoiced in 90 days) x 90.");

    expect(screen.getByTestId("tile-ar")).toHaveTextContent("70 open invoices");
    expect(screen.getByTestId("tile-overdue")).toHaveTextContent("31 invoices past due");

    // The rate never stands alone: its counts are beside it.
    const auto = screen.getByTestId("tile-auto");
    expect(within(auto).getByRole("heading")).toHaveTextContent("Auto-apply rate (last 30 days)");
    expect(auto).toHaveTextContent("30.8%");
    expect(auto).toHaveTextContent("12 of 39 (30.8%) payments applied by rule R1");
    expect(auto).toHaveTextContent("1 not customer payments (left out)");
  });

  it("draws five aging bars, each with its amount and count written out", async () => {
    fakeApi({ "GET /api/v1/dashboard": { body: DASH } });
    wrap(<DashboardPage onNavigate={() => undefined} />);
    const list = await screen.findByRole("list", { name: "Aging buckets" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(5);
    expect(items[0]).toHaveTextContent("Current (not yet due)");
    expect(items[0]).toHaveTextContent("39 invoices");
    expect(items[4]).toHaveTextContent("90+ days");
    expect(items[4]).toHaveTextContent("2 invoices");
    // The biggest bucket fills the row; the others are in proportion (decorative only).
    const bar = (key: string) =>
      screen.getByTestId(`bucket-${key}`).querySelector("[aria-hidden] > span") as HTMLElement;
    expect(bar("current").style.width).toBe("100%");
    expect(parseFloat(bar("days_1_30").style.width)).toBeCloseTo((200000 / 769999.5) * 100, 3);
    expect(screen.getByTestId("bucket-current").querySelector("[aria-hidden]")).not.toBeNull();
  });

  it("links every tile to the page that explains it", async () => {
    const onNavigate = vi.fn();
    fakeApi({ "GET /api/v1/dashboard": { body: DASH } });
    wrap(<DashboardPage onNavigate={onNavigate} />);
    await screen.findByTestId("tile-dso");
    const link = (testId: string) => within(screen.getByTestId(testId)).getByRole("link");
    expect(link("tile-dso")).toHaveAttribute("href", "/invoices?status=open");
    expect(link("tile-ar")).toHaveAttribute("href", "/invoices?status=open");
    expect(link("tile-overdue")).toHaveAttribute("href", "/collections");
    expect(link("tile-auto")).toHaveAttribute("href", "/queue");
    expect(screen.getByRole("link", { name: "Al Noor Medical Supplies" })).toHaveAttribute(
      "href",
      "/invoices?customer_id=44444444-4444-4444-8444-444444444444",
    );
    const queue = screen.getByTestId("queue-health");
    expect(
      within(queue).getByRole("link", { name: "Payment matches waiting for approval" }),
    ).toHaveAttribute("href", "/queue");
    expect(within(queue).getByRole("link", { name: "Emails that need a person" })).toHaveAttribute(
      "href",
      "/inbox",
    );
    expect(within(queue).getByText("3 days")).toBeInTheDocument(); // 72 h
    expect(within(screen.getByTestId("disputes-breakdown")).getByRole("link")).toHaveAttribute(
      "href",
      "/disputes",
    );

    await userEvent.click(link("tile-auto"));
    expect(onNavigate).toHaveBeenCalledWith("/queue");
  });

  it("asks for the as-of date it was given and explains a missing DSO", async () => {
    const api = fakeApi({
      "GET /api/v1/dashboard": {
        body: {
          ...DASH,
          dso: {
            ...DASH.dso,
            days: null,
            reason: "No invoices issued in the 90 days to the as-of date: DSO is undefined.",
          },
        },
      },
    });
    wrap(<DashboardPage asOf="2026-11-10" onNavigate={() => undefined} />);
    const dso = await screen.findByTestId("tile-dso");
    expect(dso).toHaveTextContent("—");
    expect(dso).toHaveTextContent("DSO is undefined");
    // 6.6c: the page also asks who is signed in (the getting-started card is for admins).
    expect(api.calls.find((x) => x.path.startsWith("/api/v1/dashboard"))?.path).toBe(
      "/api/v1/dashboard?as_of=2026-11-10",
    );
  });

  it("adds up collection cases by status and paused reason", () => {
    expect(caseRows(DASH)).toEqual([
      { label: "Active", count: 7 },
      { label: "Paused: Dispute", count: 3 },
    ]);
    expect(countOf(c(0, null), 0)).toBe("0 of 0");
  });
});

describe("the first page after login", () => {
  const me = (role: string) => ({ "GET /api/v1/me": { body: { role } } });

  it("is the dashboard for controllers and tenant admins", async () => {
    for (const role of ["controller", "tenant_admin"]) {
      queryClient.clear();
      fakeApi(me(role));
      expect(await landingPage()).toBe("/dashboard");
    }
  });

  it("stays the review queue for analysts and viewers", async () => {
    for (const role of ["analyst", "viewer"]) {
      queryClient.clear();
      fakeApi(me(role));
      expect(await landingPage()).toBe("/queue");
    }
  });
});
