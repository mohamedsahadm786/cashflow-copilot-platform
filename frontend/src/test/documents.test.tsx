/**
 * Settings → Documents (P2-11), against a fake backend: the list with its status chips
 * (Ready: N sections / Indexing… / Failed: reason), the upload form and Delete only with
 * `manage_documents`, the upload sent as the raw PDF with its kind and customer, a refusal
 * shown as the server words it, and Delete asking first.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas } from "../api/client";
import { DocumentsTab } from "../pages/SettingsDocuments";
import { ROLE_PERMISSIONS, fakeApi, problem } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function me(role: string): Schemas["MeResponse"] {
  return {
    user_id: "66666666-6666-4666-8666-666666666666",
    tenant_id: "77777777-7777-4777-8777-777777777777",
    tenant_slug: "desertfalcon",
    tenant_name: "Desert Falcon Trading LLC",
    email: `${role}@desertfalcon.example.com`,
    display_name: role,
    role,
    approval_limits: [],
    permissions: ROLE_PERMISSIONS[role] ?? [],
  };
}

const TECHMART = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const MSA_ID = "11111111-1111-4111-8111-111111111111";
const POLICY_ID = "22222222-2222-4222-8222-222222222222";
const FAILED_ID = "33333333-3333-4333-8333-333333333333";

function item(over: Partial<Schemas["DocumentItem"]>): Schemas["DocumentItem"] {
  return {
    id: MSA_ID,
    document_id: MSA_ID,
    upload_id: null,
    title: "MSA – Rimalcrest and TechMart",
    kind: "msa",
    customer_id: TECHMART,
    customer_name: "TechMart Electronics LLC",
    pages: 7,
    sections: 37,
    status: "ready",
    reason: null,
    file_name: "msa_01_techmart.pdf",
    replaces_document_id: null,
    uploaded_by: "Priya Controller",
    uploaded_at: "2026-12-21T08:00:00Z",
    ...over,
  };
}

const LIST: Schemas["DocumentListOut"] = {
  indexing: false,
  items: [
    item({
      id: FAILED_ID,
      document_id: null,
      upload_id: FAILED_ID,
      title: "scan_policy",
      kind: "policy",
      customer_id: null,
      customer_name: null,
      sections: null,
      status: "failed",
      reason: "The AI service did not answer: upload the file again later",
      file_name: "scan_policy.pdf",
    }),
    item({}),
    item({
      id: POLICY_ID,
      document_id: POLICY_ID,
      title: "Credit Policy",
      kind: "policy",
      customer_id: null,
      customer_name: null,
      sections: 15,
      file_name: null,
      uploaded_by: null,
    }),
  ],
};

const CUSTOMERS: Schemas["CustomerChoices"] = {
  items: [
    { id: TECHMART, name: "TechMart Electronics LLC", has_contract: true },
    {
      id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
      name: "Gulf Stars Trading Co.",
      has_contract: false,
    },
  ],
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Settings → Documents", () => {
  it("lists documents with their status: ready with sections, failed with the reason", async () => {
    fakeApi({
      "GET /api/v1/me": { body: me("viewer") },
      "GET /api/v1/documents": { body: LIST },
    });
    wrap(<DocumentsTab />);
    expect(await screen.findByText("Ready: 37 sections")).toBeInTheDocument();
    expect(screen.getByText("Ready: 15 sections")).toBeInTheDocument();
    expect(
      screen.getByText("Failed: The AI service did not answer: upload the file again later"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "The dispute agent cites these: each customer's contract and your company policies.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Demo data/)).toBeInTheDocument(); // loaded by our tools
  });

  it("hides upload and delete without manage_documents (an analyst)", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("analyst") },
      "GET /api/v1/documents": { body: LIST },
    });
    wrap(<DocumentsTab />);
    await screen.findByText("Ready: 37 sections");
    expect(screen.queryByRole("form", { name: "Upload a document" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Delete/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Dismiss/ })).not.toBeInTheDocument();
    expect(calls.some((c) => c.path === "/api/v1/customers")).toBe(false);
  });

  it("shows an indexing upload and refreshes until it is done", async () => {
    let n = 0;
    fakeApi({
      "GET /api/v1/me": { body: me("controller") },
      "GET /api/v1/customers": { body: CUSTOMERS },
      "GET /api/v1/documents": () => {
        n += 1;
        return n === 1
          ? {
              body: {
                indexing: true,
                items: [item({ status: "indexing", sections: null, document_id: null })],
              },
            }
          : { body: { indexing: false, items: [item({})] } };
      },
    });
    wrap(<DocumentsTab />);
    expect(await screen.findByText("Indexing…")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("Ready: 37 sections")).toBeInTheDocument(), {
      timeout: 5_000,
    });
  });

  it("uploads a contract as the raw PDF for the chosen customer", async () => {
    const user = userEvent.setup();
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("controller") },
      "GET /api/v1/documents": { body: { indexing: false, items: [] } },
      "GET /api/v1/customers": { body: CUSTOMERS },
      "POST /api/v1/documents": {
        status: 202,
        body: { upload_id: "u-1", status: "queued", document_id: null, reason: null },
      },
    });
    wrap(<DocumentsTab />);
    const form = await screen.findByRole("form", { name: "Upload a document" });
    const pdf = new File(["%PDF-1.7 fake"], "techmart-2027.pdf", { type: "application/pdf" });
    await user.upload(within(form).getByLabelText(/PDF file/), pdf);
    await screen.findByRole("option", { name: "TechMart Electronics LLC" });
    await user.selectOptions(within(form).getByLabelText("Customer"), TECHMART);
    expect(
      within(form).getByText(/replaces TechMart Electronics LLC's current contract/),
    ).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Upload" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Uploaded.");
    const post = calls.find((c) => c.method === "POST");
    expect(post?.path).toContain("kind=msa");
    expect(post?.path).toContain(`customer_id=${TECHMART}`);
    expect(post?.path).toContain("file_name=techmart-2027.pdf");
    expect(post?.headers.get("Content-Type")).toBe("application/octet-stream");
    expect(post?.body).toBe("%PDF-1.7 fake");
  });

  it("asks for a customer before uploading a contract, and shows the server's refusal", async () => {
    const user = userEvent.setup();
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("tenant_admin") },
      "GET /api/v1/documents": { body: LIST },
      "GET /api/v1/customers": { body: CUSTOMERS },
      "POST /api/v1/documents": problem(
        422,
        "no-text",
        "No text found: scanned PDFs aren't supported yet",
      ),
    });
    wrap(<DocumentsTab />);
    const form = await screen.findByRole("form", { name: "Upload a document" });
    await user.upload(
      within(form).getByLabelText(/PDF file/),
      new File(["%PDF-1.7"], "scan.pdf", { type: "application/pdf" }),
    );
    await user.click(within(form).getByRole("button", { name: "Upload" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent(
      "Pick the customer this contract is with.",
    );
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    await user.click(within(form).getByLabelText("Company policy"));
    expect(within(form).getByRole("option", { name: "Credit Policy" })).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Upload" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent(
      "No text found: scanned PDFs aren't supported yet",
    );
    expect(calls.find((c) => c.method === "POST")?.path).toContain("kind=policy");
  });

  it("refuses a file over 10 MB without sending it", async () => {
    const user = userEvent.setup();
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("controller") },
      "GET /api/v1/documents": { body: { indexing: false, items: [] } },
      "GET /api/v1/customers": { body: CUSTOMERS },
    });
    wrap(<DocumentsTab />);
    const form = await screen.findByRole("form", { name: "Upload a document" });
    const big = new File(["x"], "big.pdf", { type: "application/pdf" });
    Object.defineProperty(big, "size", { value: 10 * 1024 * 1024 + 1 });
    await user.upload(within(form).getByLabelText(/PDF file/), big);
    await user.click(within(form).getByRole("button", { name: "Upload" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("larger than 10 MB");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("deletes a document only after the person confirms", async () => {
    const user = userEvent.setup();
    const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
    vi.stubGlobal("confirm", confirm);
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: me("controller") },
      "GET /api/v1/documents": { body: LIST },
      "GET /api/v1/customers": { body: CUSTOMERS },
      [`DELETE /api/v1/documents/${POLICY_ID}`]: { body: { deleted: "document" } },
    });
    wrap(<DocumentsTab />);
    const del = await screen.findByRole("button", { name: "Delete Credit Policy" });
    await user.click(del);
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await user.click(del);
    await waitFor(() => {
      expect(calls.some((c) => c.method === "DELETE")).toBe(true);
    });
    expect(confirm).toHaveBeenLastCalledWith(
      'Delete "Credit Policy"? The dispute agent will no longer cite it.',
    );
    expect(screen.getByRole("button", { name: "Dismiss scan_policy" })).toBeInTheDocument();
  });
});
