/** Phase 1.10 screens: the controller's inbox tab, the upload button, the audit log. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setAccessToken } from "../api/client";
import { AuditPage } from "../pages/AuditPage";
import { tabsFor } from "../pages/QueuePage";
import { UploadButton } from "../pages/UploadButton";
import { ROLE_PERMISSIONS, fakeApi, problem } from "./fakeApi";

// P1-07: the upload button shows only for a role that may upload (an analyst here).
const ANALYST = {
  user_id: "66666666-6666-4666-8666-666666666666",
  tenant_id: "77777777-7777-4777-8777-777777777777",
  tenant_slug: "rimalcrest",
  tenant_name: "Rimalcrest Distribution LLC",
  email: "priya@rimalcrest-distribution.example.com",
  display_name: "Priya",
  role: "analyst",
  approval_limits: [],
  permissions: ROLE_PERMISSIONS.analyst,
};

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  setAccessToken("token-1");
});
afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
});

describe("the queue tabs", () => {
  it("puts the approval inbox first for a controller, and hides it from an analyst", () => {
    expect(tabsFor("controller").map((t) => t.label)[0]).toBe("Waiting for my approval");
    expect(tabsFor("tenant_admin")[0]?.key).toBe("waiting_for_me");
    expect(tabsFor("analyst").map((t) => t.key)).not.toContain("waiting_for_me");
    expect(tabsFor(undefined)[0]?.key).toBe("review");
  });
});

describe("uploading a bank file", () => {
  it("sends the raw file with its name and reports what matching did", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ANALYST },
      "POST /api/v1/bank-statements": {
        body: {
          statement_id: "s",
          created: true,
          format: "mt940",
          line_count: 8,
          credit_count: 4,
          auto_applied: 3,
          review: 1,
          unmatched: 0,
        },
      },
    });
    wrap(<UploadButton />);
    const file = new File([":20:X\n"], "statement_2026-11-11.mt940", { type: "" });
    await userEvent.upload(await screen.findByLabelText("Bank file"), file);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "4 payments → 3 applied automatically, 1 for review, 0 unmatched",
    );
    const post = calls.find((c) => c.method === "POST");
    expect(post?.path).toBe("/api/v1/bank-statements?file_name=statement_2026-11-11.mt940");
    expect(post?.headers.get("Content-Type")).toBe("application/octet-stream");
  });

  it("says so when the matching workflow is still running", async () => {
    fakeApi({
      "GET /api/v1/me": { body: ANALYST },
      "POST /api/v1/bank-statements": {
        body: {
          statement_id: "s",
          created: true,
          format: "mt940",
          line_count: 8,
          credit_count: 4,
          auto_applied: 0,
          review: 0,
          unmatched: 0,
          matching: "running",
          workflow_id: "t:bank:a3f9",
        },
      },
    });
    wrap(<UploadButton />);
    const file = new File([":20:X\n"], "statement_2026-11-12.mt940", { type: "" });
    await userEvent.upload(await screen.findByLabelText("Bank file"), file);
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Matching is still running");
    expect(status).not.toHaveTextContent("0 applied automatically");
  });

  it("explains a refused file", async () => {
    fakeApi({
      "GET /api/v1/me": { body: ANALYST },
      "POST /api/v1/bank-statements": problem(
        422,
        "bad-bank-file",
        "The bank file was refused",
        "the statement doesn't balance (off by 0.01)",
      ),
    });
    wrap(<UploadButton />);
    await userEvent.upload(await screen.findByLabelText("Bank file"), new File(["x"], "bad.mt940"));
    expect(await screen.findByRole("status")).toHaveTextContent("doesn't balance (off by 0.01)");
  });

  it("refuses more than 10 MB before sending anything", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": { body: ANALYST },
    });
    wrap(<UploadButton />);
    const big = new File([new Uint8Array(10 * 1024 * 1024 + 1)], "big.csv");
    await userEvent.upload(await screen.findByLabelText("Bank file"), big);
    expect(await screen.findByRole("status")).toHaveTextContent("larger than 10 MB");
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0); // nothing uploaded
  });

  it("is not shown to a tenant admin (P1-07: the server would refuse it)", async () => {
    fakeApi({
      "GET /api/v1/me": {
        body: { ...ANALYST, role: "tenant_admin", permissions: ROLE_PERMISSIONS.tenant_admin },
      },
    });
    const { container } = wrap(<UploadButton />);
    await waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
    expect(screen.queryByText("Upload bank file")).toBeNull();
  });
});

describe("the audit log", () => {
  it("shows who did what, and that the chain is intact", async () => {
    fakeApi({
      "GET /api/v1/audit": {
        body: {
          entries: [
            {
              seq: 52,
              occurred_at: "2026-11-16T01:15:02.123456Z",
              actor_type: "user",
              actor_id: "u",
              actor_name: "Omar Haddad",
              action: "payment_proposal.approved",
              subject_type: "payment_proposal",
              subject_id: "p",
              details: { amount: "89950.00" },
              hash: "4bf9c1d2e3f4a5b6c7d8",
            },
          ],
          next_before_seq: null,
        },
      },
      "GET /api/v1/audit/verify": {
        body: { ok: true, rows_checked: 52, broken_at_seq: null, reason: null, head_hash: "h" },
      },
    });
    wrap(<AuditPage />);
    expect(await screen.findByText("Omar Haddad")).toBeInTheDocument();
    expect(screen.getByText("payment_proposal.approved")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("Chain intact: 52 entries checked");
    });
  });
});
