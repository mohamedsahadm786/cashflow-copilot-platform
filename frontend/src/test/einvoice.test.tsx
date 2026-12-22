/**
 * E-invoicing on screen (phase 4.3), against a fake backend: each invoice's e-invoice status
 * (rejected with the ASP's reason; accepted is never shown as paid), and a collection case
 * paused because its e-invoice was rejected.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { caseStatus } from "../pages/CollectionsPage";
import { InvoicesPage } from "../pages/InvoicesPage";
import { fakeApi } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

const row: Schemas["InvoiceOut"] = {
  id: "44444444-4444-4444-8444-444444444444",
  number: "INV-2026-0076",
  customer_id: "33333333-3333-4333-8333-333333333333",
  customer_name: "Al Noor Medical Supplies",
  issue_date: "2026-09-16",
  due_date: "2026-10-16",
  currency: "AED",
  total_amount: "24085.00",
  open_amount: "24085.00",
  status: "open",
  paid_amount: "0.00",
  credited_amount: "0.00",
  settlement_status: "open",
  credit_notes: [],
  sales_hold: false,
  einvoice_status: "rejected",
  einvoice_reason: "Buyer TRN does not match the FTA register",
};

describe("e-invoicing", () => {
  it("shows each invoice's e-invoice status, the rejection with its reason", async () => {
    fakeApi({
      "GET /api/v1/invoices": {
        body: {
          items: [
            row,
            {
              ...row,
              id: "55555555-5555-4555-8555-555555555555",
              number: "INV-2026-0077",
              einvoice_status: "accepted",
              einvoice_reason: null,
            },
            {
              ...row,
              id: "66666666-6666-4666-8666-666666666666",
              number: "INV-2026-0078",
              einvoice_status: null,
              einvoice_reason: null,
            },
          ],
          next_after: null,
        },
      },
    });
    wrap(<InvoicesPage />);
    expect(await screen.findByText("Rejected")).toBeInTheDocument();
    expect(screen.getByText("Buyer TRN does not match the FTA register")).toBeInTheDocument();
    const accepted = screen.getByText("Accepted");
    expect(accepted).toHaveAttribute("title", expect.stringContaining("Not a payment"));
    // AP is not a payment: the accepted invoice's row still says Open, never Paid.
    const acceptedRow = accepted.closest("tr");
    expect(acceptedRow).not.toBeNull();
    expect(within(acceptedRow as HTMLElement).getByText("Open")).toBeInTheDocument();
    expect(within(acceptedRow as HTMLElement).queryByText("Paid")).not.toBeInTheDocument();
  });

  it("says a case is paused because its e-invoice was rejected", () => {
    const paused = {
      status: "paused",
      paused_reason: "einvoice_rejected",
      next_action_on: null,
      outcome: null,
    } as unknown as Parameters<typeof caseStatus>[0];
    expect(caseStatus(paused)).toBe("Paused: e-invoice rejected (fix and resend)");
  });
});
