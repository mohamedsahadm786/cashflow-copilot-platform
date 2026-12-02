/**
 * Collections on screen (phase 4.1), against a fake backend: the list with the paused reason,
 * the case with its final-notice draft (Approve greyed out for an analyst with the reason;
 * the "Edited by" badge), Stop needs a comment, and the Reminders settings' ranges.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { CollectionDetail, CollectionsPage } from "../pages/CollectionsPage";
import { dunningError } from "../pages/SettingsPage";
import { fakeApi } from "./fakeApi";

const CASE = "11111111-1111-4111-8111-111111111111";
const MSG = "22222222-2222-4222-8222-222222222222";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const row: Schemas["CollectionCaseOut"] = {
  id: CASE,
  invoice_id: "33333333-3333-4333-8333-333333333333",
  invoice_number: "INV-2026-0076",
  customer_id: "44444444-4444-4444-8444-444444444444",
  customer_name: "Al Noor Medical Supplies",
  open_amount: "24085.00",
  currency: "AED",
  due_date: "2026-10-16",
  days_overdue: 30,
  step: null,
  step_name: null,
  status: "waiting_approval",
  paused_reason: null,
  next_action_on: null,
  outcome: null,
  promised_until: null,
  waiting_for_approval: true,
};

function detail(blocked: string | null, editedBy: string | null): Schemas["CollectionCaseDetail"] {
  return {
    ...row,
    issue_date: "2026-09-16",
    invoice_total: "24085.00",
    may_decide: true,
    tasks: [],
    timeline: [
      {
        at: "2026-11-15T09:00:00+04:00",
        action: "collection_case.reminder_drafted",
        actor_type: "system",
        actor_name: null,
        details: { step: 3, source: "model" },
      },
    ],
    drafts: [
      {
        id: "55555555-5555-4555-8555-555555555555",
        step: 3,
        step_name: "final_notice",
        tone: "final",
        language: "en",
        source: "model",
        prompt: "collection_reminder@v1",
        model: "claude-sonnet-5-5",
        fallback_reason: null,
        failed_checks: [],
        status: "pending",
        created_at: "2026-11-15T09:00:00+04:00",
        message: {
          id: MSG,
          dispute_id: null,
          collection_case_id: CASE,
          required_role: "controller",
          to_email: "maryam.haddad@alnoormedical.example.com",
          subject: "Final notice: invoice INV-2026-0076",
          body: "Dear Maryam Haddad,\n\nThis is our final notice for invoice INV-2026-0076.",
          language: "en",
          template: "collection_reminder@v1",
          status: "draft",
          approved_by: null,
          edited_by: null,
          sent_at: null,
          blocked_reason: null,
          edited_by_name: editedBy,
          edited_by_me: false,
          approve_blocked_reason: blocked,
        },
      },
    ],
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("collections", () => {
  it("lists the cases with a paused reason in words", async () => {
    fakeApi({
      "GET /api/v1/collections": {
        body: {
          items: [
            row,
            {
              ...row,
              id: "66666666-6666-4666-8666-666666666666",
              customer_name: "Abu Dhabi Hospitality Group",
              status: "paused",
              paused_reason: "sales_hold",
              waiting_for_approval: false,
            },
          ],
        },
      },
    });
    const open = vi.fn();
    wrap(<CollectionsPage onOpen={open} />);
    const statuses = await screen.findAllByTestId("case-status");
    expect(statuses.map((s) => s.textContent)).toEqual([
      "Waiting for approval",
      "Paused: a sales hold (open CRM deal)",
    ]);
    await userEvent.click(screen.getByText("Al Noor Medical Supplies"));
    expect(open).toHaveBeenCalledWith(CASE);
  });

  it("greys out Approve on a final notice for an analyst, and shows who edited it", async () => {
    const reason =
      "A final notice needs a controller's approval. analyst may approve the earlier reminders, not the final notice.";
    fakeApi({ [`GET /api/v1/collections/${CASE}`]: { body: detail(reason, "Omar") } });
    wrap(<CollectionDetail caseId={CASE} />);
    const approve = await screen.findByRole("button", { name: "Approve reminder" });
    expect(approve).toBeDisabled();
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.getByTestId("reply-edited-by")).toHaveTextContent("Edited by Omar");
    expect(screen.getByText(/· needs a controller's approval/)).toBeInTheDocument();
  });

  it("needs a comment to stop the reminders", async () => {
    const { calls } = fakeApi({
      [`GET /api/v1/collections/${CASE}`]: { body: detail(null, null) },
      [`POST /api/v1/collections/${CASE}/stop`]: {
        body: { ...row, status: "stopped", outcome: "stopped_by_person" },
      },
    });
    wrap(<CollectionDetail caseId={CASE} />);
    const stop = await screen.findByRole("button", { name: "Stop reminders" });
    expect(stop).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Comment"), "Paid by cheque, clearing");
    await userEvent.click(stop);
    expect(await screen.findByRole("status")).toHaveTextContent("Stopped");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      comment: "Paid by cheque, clearing",
    });
  });

  it("checks the reminder days like the API", () => {
    const ok = { friendly_day: "1", firm_day: "15", final_day: "30", stop_day: "45" };
    expect(dunningError(ok)).toBeNull();
    expect(dunningError({ ...ok, stop_day: "121" })).toMatch(/1 to 120/);
    expect(dunningError({ ...ok, firm_day: "30" })).toMatch(/strictly increasing/);
  });
});
