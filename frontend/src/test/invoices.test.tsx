/**
 * P1-11 (22 Dec live run): an invoice settled by a partial credit note was read as "partially
 * paid". The Invoices page shows the settlement status and each credit note, never "paid".
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { statusLabel } from "../format";
import { InvoicesPage } from "../pages/InvoicesPage";
import { fakeApi } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

// The live example: AED 660.00, a AED 264.00 credit note for D-2026-0001, nothing paid.
const credited: Schemas["InvoiceOut"] = {
  id: "11111111-1111-4111-8111-111111111111",
  number: "INV-2026-0001",
  customer_id: "33333333-3333-4333-8333-333333333333",
  customer_name: "Al Noor Medical Supplies",
  issue_date: "2026-09-01",
  due_date: "2026-10-01",
  currency: "AED",
  total_amount: "660.00",
  open_amount: "396.00",
  status: "partially_paid",
  paid_amount: "0.00",
  credited_amount: "264.00",
  settlement_status: "partially_credited",
  credit_notes: [{ number: "RINV/2026/00001", amount: "264.00", dispute: "D-2026-0001" }],
  sales_hold: true,
  einvoice_status: null,
  einvoice_reason: null,
};

function rowOf(number: string): HTMLElement {
  const row = screen.getByText(number).closest("tr");
  expect(row).not.toBeNull();
  return row as HTMLElement;
}

describe("credit notes on the Invoices page", () => {
  it("shows a partial credit as credited, with its credit note, never as paid", async () => {
    fakeApi({
      "GET /api/v1/invoices": {
        body: {
          items: [
            credited,
            {
              ...credited,
              id: "22222222-2222-4222-8222-222222222222",
              number: "INV-2026-0002",
              open_amount: "300.00",
              paid_amount: "96.00",
              credited_amount: "264.00",
              settlement_status: "partially_paid_and_credited",
              credit_notes: [{ number: null, amount: "264.00", dispute: "D-2026-0002" }],
            },
            {
              ...credited,
              id: "33333333-3333-4333-8333-333333333334",
              number: "INV-2026-0003",
              open_amount: "0.00",
              status: "paid",
              paid_amount: "396.00",
              settlement_status: "paid_and_credited",
              credit_notes: [
                { number: "RINV/2026/00003", amount: "264.00", dispute: "D-2026-0003" },
              ],
            },
            {
              ...credited,
              id: "44444444-4444-4444-8444-444444444444",
              number: "INV-2026-0004",
              open_amount: "160.00",
              status: "partially_paid",
              paid_amount: "500.00",
              credited_amount: "0.00",
              settlement_status: "partially_paid",
              credit_notes: [],
            },
          ],
          next_after: null,
        },
      },
    });
    wrap(<InvoicesPage />);
    await screen.findByText("INV-2026-0001");

    const first = rowOf("INV-2026-0001");
    expect(within(first).getByText("Partly credited")).toBeInTheDocument();
    expect(within(first).getByText("Credit note RINV/2026/00001 · AED 264.00")).toBeInTheDocument();
    expect(within(first).queryByText(/paid/i)).not.toBeInTheDocument();
    // The stored status is still partially_paid, so the sales hold badge shows (unchanged).
    expect(within(first).getByText("Sales hold")).toBeInTheDocument();

    const second = rowOf("INV-2026-0002");
    expect(within(second).getByText("Partly paid and credited")).toBeInTheDocument();
    expect(within(second).getByText("Credit note for D-2026-0002")).toBeInTheDocument();

    const third = rowOf("INV-2026-0003");
    expect(within(third).getByText("Paid and credited")).toBeInTheDocument();
    expect(within(third).queryByText("Sales hold")).not.toBeInTheDocument();

    // No credit note: the stored status, as before.
    const fourth = rowOf("INV-2026-0004");
    expect(within(fourth).getByText("Partially paid")).toBeInTheDocument();
    expect(within(fourth).queryByText(/Credit note/)).not.toBeInTheDocument();
  });

  it("labels every settlement status in words", () => {
    expect(statusLabel("partially_credited")).toBe("Partly credited");
    expect(statusLabel("partially_paid_and_credited")).toBe("Partly paid and credited");
    expect(statusLabel("paid_and_credited")).toBe("Paid and credited");
    expect(statusLabel("credited")).toBe("Credited");
  });
});
