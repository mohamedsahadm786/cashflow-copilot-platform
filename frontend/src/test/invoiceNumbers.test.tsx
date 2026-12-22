/**
 * The invoice number format in Settings → Matching (fix list P2-17), against a fake backend:
 * the format with where it came from and the company's own invoices that fit it, the local
 * checks, a save (the source becomes "set by an admin") and the server's refusal with its
 * reason.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { SettingsPage, formatError } from "../pages/SettingsPage";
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

const FROM_ERP: Schemas["InvoiceNumberFormatOut"] = {
  pattern: "INV/\\d{4}/\\d{5}",
  source: "erp",
  examples: ["INV/2026/00003", "INV/2026/00002", "INV/2026/00001"],
};

/** userEvent.type reads `{` as a key name: set the whole value at once. */
function setValue(input: HTMLElement, value: string) {
  fireEvent.change(input, { target: { value } });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("invoice number format", () => {
  it("shows the format from the ERP with the company's own numbers", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/settings/invoice-numbers": { body: FROM_ERP },
    });
    wrap(<SettingsPage />);
    await userEvent.click(await screen.findByRole("tab", { name: "Matching" }));
    expect(await screen.findByLabelText("Invoice number format")).toHaveValue("INV/\\d{4}/\\d{5}");
    expect(screen.getByTestId("format-source")).toHaveTextContent("from your ERP");
    expect(screen.getByTestId("format-examples")).toHaveTextContent(
      "INV/2026/00003, INV/2026/00002, INV/2026/00001",
    );
    expect(screen.getByText(/Digits are written \\d\{n\}/)).toBeInTheDocument();
  });

  it("saves a new format, which is then the admin's", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/settings/invoice-numbers": {
        body: { pattern: "INV-\\d{4}-\\d{4}", source: "default", examples: [] },
      },
      "PUT /api/v1/settings/invoice-numbers": {
        body: { ...FROM_ERP, source: "admin" },
      },
    });
    wrap(<SettingsPage />);
    await userEvent.click(await screen.findByRole("tab", { name: "Matching" }));
    const input = await screen.findByLabelText("Invoice number format");
    expect(screen.getByTestId("format-source")).toHaveTextContent("default");
    expect(screen.getByText(/None of your synced invoices fit/)).toBeInTheDocument();

    setValue(input, "INV/(");
    expect(screen.getByText("Not a valid pattern")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save format" })).toBeDisabled();

    setValue(input, " INV/\\d{4}/\\d{5} ");
    await userEvent.click(screen.getByRole("button", { name: "Save format" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved");
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ pattern: "INV/\\d{4}/\\d{5}" });
    expect(screen.getByTestId("format-source")).toHaveTextContent("set by an admin");
    expect(screen.getByTestId("format-examples")).toHaveTextContent("INV/2026/00001");
  });

  it("shows the server's reason when it refuses", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/settings/invoice-numbers": { body: FROM_ERP },
      "PUT /api/v1/settings/invoice-numbers": problem(
        422,
        "invalid-invoice-format",
        "Invoice number format refused",
        "no backreferences (\\1, \\g<name>)",
      ),
    });
    wrap(<SettingsPage />);
    await userEvent.click(await screen.findByRole("tab", { name: "Matching" }));
    setValue(await screen.findByLabelText("Invoice number format"), "INV(\\d)\\1");
    await userEvent.click(screen.getByRole("button", { name: "Save format" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no backreferences");
  });

  it("is not offered to an analyst", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("analyst") },
    });
    wrap(<SettingsPage />);
    await screen.findByRole("tab", { name: "Documents" });
    expect(screen.queryByRole("tab", { name: "Matching" })).not.toBeInTheDocument();
  });

  it("checks what a browser can before saving", () => {
    expect(formatError("INV/\\d{4}/\\d{5}")).toBeNull();
    expect(formatError("  ")).toBe("Required");
    expect(formatError("[")).toBe("Not a valid pattern");
    expect(formatError("X".repeat(101))).toBe("At most 100 characters");
  });
});
