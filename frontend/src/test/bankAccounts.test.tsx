/**
 * The tenant admin's bank accounts screen (phase 2.4d), against a fake backend: the list, adding
 * an account (the IBAN is sent as typed; the server normalises it), the server's refusal shown
 * as a message, and removing one.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { BankAccountsPage } from "../pages/BankAccountsPage";
import { fakeApi, problem } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const MAIN: Schemas["BankAccountOut"] = {
  id: "44444444-4444-4444-8444-444444444444",
  iban: "AE070330000110123456001",
  label: "Main AED",
  created_at: "2026-11-22T09:30:00Z",
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("bank accounts", () => {
  it("lists the accounts and adds one as typed", async () => {
    let accounts: Schemas["BankAccountOut"][] = [MAIN];
    const { calls } = fakeApi({
      "GET /api/v1/bank-accounts": () => ({ body: { accounts } }),
      "POST /api/v1/bank-accounts": () => {
        const added = {
          ...MAIN,
          id: "55555555-5555-4555-8555-555555555555",
          iban: "AE919900000000000000002",
          label: null,
        };
        accounts = [...accounts, added];
        return { status: 201, body: added };
      },
    });
    wrap(<BankAccountsPage />);
    expect(await screen.findByText("AE070330000110123456001")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("IBAN"), "ae91 9900 0000 0000 0000 002");
    await userEvent.click(screen.getByRole("button", { name: "Add account" }));

    expect(await screen.findByText("AE919900000000000000002")).toBeInTheDocument();
    const post = calls.find((c) => c.method === "POST");
    expect(post?.body).toEqual({ iban: "ae91 9900 0000 0000 0000 002", label: null });
  });

  it("shows the server's refusal and removes an account", async () => {
    let accounts: Schemas["BankAccountOut"][] = [MAIN];
    fakeApi({
      "GET /api/v1/bank-accounts": () => ({ body: { accounts } }),
      "POST /api/v1/bank-accounts": problem(
        422,
        "invalid-iban",
        "That is not an IBAN",
        "2 letters, 2 digits, then 11 to 30 letters or digits",
      ),
      [`DELETE /api/v1/bank-accounts/${MAIN.id}`]: () => {
        accounts = [];
        return { status: 204 };
      },
    });
    wrap(<BankAccountsPage />);
    await screen.findByText("AE070330000110123456001");

    await userEvent.type(screen.getByLabelText("IBAN"), "1234 5678 9012 3456");
    await userEvent.click(screen.getByRole("button", { name: "Add account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("2 letters, 2 digits");

    await userEvent.click(screen.getByRole("button", { name: "Remove 6001" }));
    await waitFor(() => {
      expect(screen.getByText(/No account yet/)).toBeInTheDocument();
    });
  });
});
