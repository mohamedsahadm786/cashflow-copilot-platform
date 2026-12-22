/**
 * Component tests for the screens of phase 1.9, against a fake backend (no server needed).
 * What a person does: sign in, read a suggestion, approve it, see what happened; and the
 * safety nets: one Idempotency-Key per click, the refresh dance on a 401, maker-checker
 * shown as a message, a manual match that can't exceed the payment.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, isSignedIn, setAccessToken, type Schemas } from "../api/client";
import { date, method, money } from "../format";
import { LineDetail } from "../pages/LineDetail";
import { LoginPage } from "../pages/LoginPage";
import { ReassignForm } from "../pages/ReassignForm";
import { fakeApi, problem } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const LINE = "11111111-1111-4111-8111-111111111111";
const PROPOSAL = "22222222-2222-4222-8222-222222222222";
const INV_A = "33333333-3333-4333-8333-333333333333";

const PROPOSAL_OUT: Schemas["ProposalOut"] = {
  proposal_id: PROPOSAL,
  status: "pending_review",
  method: "rule:multi_reference",
  confidence: "0.970",
  reason: "INV-2026-0081, INV-2026-0082 named, their open amounts sum to the payment",
  total: "89950.00",
  allocations: [
    {
      invoice_id: INV_A,
      invoice_number: "INV-2026-0081",
      customer_name: "Al Noor Medical Supplies",
      amount: "36680.00",
      invoice_open_amount: "36680.00",
    },
  ],
};

const detail: Schemas["BankLineDetail"] = {
  id: LINE,
  file_name: "statement_2026-11-08.mt940",
  line_no: 3,
  value_date: "2026-11-08",
  amount: "89950.00",
  currency: "AED",
  payer_name: null,
  reference_text: "BULK PYMT Al Noor Medical INV-2026-0081 INV-2026-0082",
  status: "review",
  unapplied_amount: "89950.00",
  proposal: PROPOSAL_OUT,
  proposals: [],
  tasks: [],
  approved_step1_by_me: false,
  approve_blocked_reason: null,
  above_every_limit: false,
  highest_approval_limit: null,
};

beforeEach(() => {
  setAccessToken("token-1");
});
afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
});

describe("format", () => {
  it("shows money, dates and methods the way an AR clerk reads them", () => {
    expect(money("89950.00")).toBe("AED 89,950.00");
    expect(date("2026-11-08")).toBe("08/11/2026");
    expect(method("rule:reference+amount+payer")).toBe("Rule: reference + amount + payer");
    expect(method("rule:reference_partial")).toBe("Rule: reference partial");
    expect(method("manual")).toBe("Matched by hand");
  });
});

describe("login", () => {
  it("signs in and keeps the token in memory only", async () => {
    setAccessToken(null);
    const { calls } = fakeApi({
      "POST /api/v1/auth/login": {
        body: { access_token: "fresh", token_type: "Bearer", expires_in: 900 },
      },
    });
    const done = vi.fn();
    render(<LoginPage onSignedIn={done} />);
    expect(screen.getByLabelText("Company code")).toHaveValue("");
    await userEvent.type(screen.getByLabelText("Company code"), "rimalcrest");
    await userEvent.type(
      screen.getByLabelText("Email"),
      "priya@rimalcrest-distribution.example.com",
    );
    await userEvent.type(screen.getByLabelText("Password"), "s3cret!");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => {
      expect(done).toHaveBeenCalled();
    });
    expect(calls[0]?.body).toEqual({
      tenant: "rimalcrest",
      email: "priya@rimalcrest-distribution.example.com",
      password: "s3cret!",
    });
    expect(isSignedIn()).toBe(true);
    expect(localStorage.length).toBe(0);
  });

  it("shows the one generic message on a wrong password", async () => {
    setAccessToken(null);
    fakeApi({
      "POST /api/v1/auth/login": problem(
        401,
        "invalid-credentials",
        "Wrong company, email or password",
      ),
    });
    render(<LoginPage onSignedIn={vi.fn()} />);
    await userEvent.type(screen.getByLabelText("Company code"), "rimalcrest");
    await userEvent.type(screen.getByLabelText("Email"), "x@y.ae");
    await userEvent.type(screen.getByLabelText("Password"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong company, email or password");
  });

  it("starts SSO for the company code with a full-page navigation (2.7)", async () => {
    const go = vi.fn();
    render(<LoginPage onSignedIn={vi.fn()} go={go} />);
    await userEvent.type(screen.getByLabelText("Company code"), "rimalcrest");
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Microsoft" }));
    expect(go).toHaveBeenLastCalledWith("/api/v1/auth/sso/entra/start?tenant=rimalcrest");
    const company = screen.getByLabelText("Company code");
    await userEvent.clear(company);
    await userEvent.type(company, "Al Noor & Co");
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Google" }));
    expect(go).toHaveBeenLastCalledWith(
      "/api/v1/auth/sso/google/start?tenant=Al%20Noor%20%26%20Co",
    );
    await userEvent.clear(company);
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Microsoft" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Enter your company code first.");
    expect(go).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["not_allowed", "Ask your administrator to invite you"],
    ["unavailable", "isn't set up for this company code"],
    ["cancelled", "Sign-in was cancelled"],
    ["something-new", "Sign-in failed"],
  ])("explains the SSO callback's ?sso_error=%s", (code, text) => {
    render(<LoginPage onSignedIn={vi.fn()} ssoError={code} />);
    expect(screen.getByRole("alert")).toHaveTextContent(text);
  });
});

describe("the API client", () => {
  it("refreshes once on a 401 and retries with the new token", async () => {
    let n = 0;
    const { calls } = fakeApi({
      "GET /api/v1/me": () =>
        n++ === 0
          ? problem(401, "unauthenticated", "Authentication required")
          : { body: { role: "analyst" } },
      "POST /api/v1/auth/refresh": {
        body: { access_token: "token-2", token_type: "Bearer", expires_in: 900 },
      },
    });
    const r = await api.GET("/api/v1/me");
    expect(r.data).toEqual({ role: "analyst" });
    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      "GET /api/v1/me",
      "POST /api/v1/auth/refresh",
      "GET /api/v1/me",
    ]);
    expect(calls[2]?.headers.get("Authorization")).toBe("Bearer token-2");
  });

  it("shares one refresh between calls that fail at the same time", async () => {
    let refreshed = false;
    const { calls } = fakeApi({
      "GET /api/v1/me": () => (refreshed ? { body: {} } : problem(401, "unauthenticated", "x")),
      "POST /api/v1/auth/refresh": () => {
        refreshed = true;
        return { body: { access_token: "token-2", token_type: "Bearer", expires_in: 900 } };
      },
    });
    await Promise.all([api.GET("/api/v1/me"), api.GET("/api/v1/me")]);
    // Two refreshes with one cookie would look like a stolen token (reuse detection).
    expect(calls.filter((c) => c.path === "/api/v1/auth/refresh")).toHaveLength(1);
  });

  it("keeps the session when the refresh is rate-limited once, then succeeds", async () => {
    let n = 0;
    const { calls } = fakeApi({
      "GET /api/v1/me": () => (n > 1 ? { body: {} } : problem(401, "unauthenticated", "x")),
      "POST /api/v1/auth/refresh": () =>
        n++ === 0
          ? {
              ...problem(429, "rate-limited", "Too many requests"),
              headers: { "Retry-After": "0" },
            }
          : { body: { access_token: "token-3", token_type: "Bearer", expires_in: 900 } },
    });
    await api.GET("/api/v1/me");
    expect(isSignedIn()).toBe(true);
    expect(calls.filter((c) => c.path === "/api/v1/auth/refresh")).toHaveLength(2);
  });

  it("ends the session when the refresh stays rate-limited", async () => {
    const { calls } = fakeApi({
      "GET /api/v1/me": problem(401, "unauthenticated", "x"),
      "POST /api/v1/auth/refresh": {
        ...problem(429, "rate-limited", "Too many requests"),
        headers: { "Retry-After": "0" },
      },
    });
    await api.GET("/api/v1/me");
    expect(isSignedIn()).toBe(false);
    // The first try plus two retries, then it gives up.
    expect(calls.filter((c) => c.path === "/api/v1/auth/refresh")).toHaveLength(3);
  });

  it("ends the session when the refresh fails", async () => {
    fakeApi({
      "GET /api/v1/me": problem(401, "unauthenticated", "x"),
      "POST /api/v1/auth/refresh": problem(
        401,
        "invalid-refresh",
        "Session expired, please log in again",
      ),
    });
    await api.GET("/api/v1/me");
    expect(isSignedIn()).toBe(false);
  });
});

describe("a payment in the review queue", () => {
  it("shows the suggestion and approves it with a fresh Idempotency-Key per click", async () => {
    const { calls } = fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: { body: detail },
      [`POST /api/v1/proposals/${PROPOSAL}/approve`]: {
        body: {
          outcome: "approved",
          subject_type: "payment_proposal",
          subject_id: PROPOSAL,
          amount: "89950.00",
          approval_id: "a",
          step: 1,
          is_final: true,
          needs_role: null,
          task_id: null,
          applied: { total: "89950.00", unapplied_left: "0.00", task_id: null },
        },
      },
    });
    wrap(<LineDetail lineId={LINE} />);
    expect(
      await screen.findByText("Rule: multi reference · confidence 0.970 · Waiting for review"),
    ).toBeInTheDocument();
    expect(screen.getByText("INV-2026-0081")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Approve AED 89,950.00" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Approved and applied: AED 89,950.00",
    );
    const approve = calls.find((c) => c.method === "POST");
    expect(approve?.headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
    expect(approve?.headers.get("Authorization")).toBe("Bearer token-1");
  });

  it("explains a two-step approval", async () => {
    fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: { body: detail },
      [`POST /api/v1/proposals/${PROPOSAL}/approve`]: {
        body: {
          outcome: "awaiting_controller",
          subject_type: "payment_proposal",
          subject_id: PROPOSAL,
          amount: "89950.00",
          approval_id: "a",
          step: 1,
          is_final: false,
          needs_role: "controller",
          task_id: null,
        },
      },
    });
    wrap(<LineDetail lineId={LINE} />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve AED 89,950.00" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "A controller must give the final approval",
    );
  });

  it("shows maker-checker as a message, not a crash", async () => {
    fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: {
        body: { ...detail, proposal: { ...PROPOSAL_OUT, method: "manual" } },
      },
      [`POST /api/v1/proposals/${PROPOSAL}/approve`]: problem(
        403,
        "maker-checker",
        "A second person must approve this",
        "You made this match yourself.",
      ),
    });
    wrap(<LineDetail lineId={LINE} />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve AED 89,950.00" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "A second person must approve this. You made this match yourself.",
    );
  });
});

describe("the Approve button (3.7b follow-up)", () => {
  const STEP1 = {
    outcome: "awaiting_controller",
    subject_type: "payment_proposal",
    subject_id: PROPOSAL,
    amount: "89950.00",
    approval_id: "a",
    step: 1,
    is_final: false,
    needs_role: "controller",
    task_id: null,
  };

  it("is disabled while the request is in flight: one click, one request", async () => {
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const { calls, fetchMock } = fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: { body: detail },
      [`POST /api/v1/proposals/${PROPOSAL}/approve`]: { body: STEP1 },
    });
    const answer = fetchMock.getMockImplementation();
    if (answer === undefined) throw new Error("fakeApi installs an implementation");
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(input, init);
      if (req.method === "POST") await gate;
      return answer(req, undefined);
    });
    wrap(<LineDetail lineId={LINE} />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve AED 89,950.00" }));
    const busy = await screen.findByRole("button", { name: "Approving…" });
    expect(busy).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    await userEvent.click(busy);
    release();
    expect(await screen.findByRole("status")).toHaveTextContent("Step 1 recorded");
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("is replaced by a note when I gave step 1", async () => {
    fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: {
        body: {
          ...detail,
          approved_step1_by_me: true,
          proposal: { ...PROPOSAL_OUT, status: "awaiting_controller" },
        },
      },
    });
    wrap(<LineDetail lineId={LINE} />);
    expect(
      await screen.findByText("You gave the first approval. Waiting for a different person."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reject" })).not.toBeInTheDocument();
  });

  it("is disabled with the reason when strict dual approval would refuse me", async () => {
    const reason =
      "Above 20,000.00 AED this company needs two people who can each approve this amount." +
      " 89,950.00 AED > 10,000.00 AED for tenant_admin. Someone whose own limit covers it" +
      " must give the first approval.";
    const { calls } = fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: { body: { ...detail, approve_blocked_reason: reason } },
    });
    wrap(<LineDetail lineId={LINE} />);
    const approve = await screen.findByRole("button", { name: "Approve AED 89,950.00" });
    expect(approve).toBeDisabled();
    expect(approve).toHaveAttribute("title", reason);
    expect(screen.getByRole("note")).toHaveTextContent(reason);
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled(); // rejecting moves no money
    await userEvent.click(approve);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  });

  it("is disabled with the reason when the final approval is over my limit", async () => {
    const reason =
      "This needs a final approval from someone whose limit covers AED 89,950.00;" +
      " your limit is AED 25,000.00 (analyst).";
    const { calls } = fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: {
        body: {
          ...detail,
          proposal: { ...PROPOSAL_OUT, status: "awaiting_controller" },
          approve_blocked_reason: reason,
        },
      },
    });
    wrap(<LineDetail lineId={LINE} />);
    const approve = await screen.findByRole("button", { name: "Approve AED 89,950.00" });
    expect(approve).toBeDisabled();
    expect(screen.getByRole("note")).toHaveTextContent(reason);
    await userEvent.click(approve);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  });

  it("offers a hand-over to the ERP instead of Approve above every limit", async () => {
    const { calls } = fakeApi({
      [`GET /api/v1/bank-lines/${LINE}`]: {
        body: {
          ...detail,
          amount: "746640.00",
          proposal: { ...PROPOSAL_OUT, total: "746640.00" },
          above_every_limit: true,
          highest_approval_limit: "250000.00",
        },
      },
      [`POST /api/v1/proposals/${PROPOSAL}/approve`]: {
        body: {
          ...STEP1,
          outcome: "needs_manual_action",
          step: null,
          needs_role: null,
          task_id: "t",
        },
      },
    });
    wrap(<LineDetail lineId={LINE} />);
    expect(
      await screen.findByText(
        "Above every approval limit in this company (highest: AED 250,000.00). It has to be" +
          " handled in the ERP under your delegation of authority.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Hand over to the ERP" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Above every approval limit: a task was created to handle it in the ERP.",
    );
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts).toHaveLength(1);
    expect(posts[0]?.path).toBe(`/api/v1/proposals/${PROPOSAL}/approve`);
  });
});

describe("matching by hand", () => {
  const unmatched: Schemas["BankLineDetail"] = {
    ...detail,
    amount: "83100.00",
    unapplied_amount: "83100.00",
    reference_text: "PAYMENT",
    status: "unmatched",
    proposal: null,
    tasks: [
      {
        id: "t",
        title: "Unmatched payment",
        status: "open",
        reason: "No rule fired; candidates for a human",
        candidates: [{ invoice_id: INV_A, number: "INV-2026-0088", open: "83100.00" }],
      },
    ],
  };
  const invoicePage = {
    items: [
      {
        id: INV_A,
        number: "INV-2026-0088",
        customer_id: "c",
        customer_name: "Oasis Building Materials",
        issue_date: "2026-08-01",
        due_date: "2026-09-30",
        currency: "AED",
        total_amount: "83100.00",
        open_amount: "83100.00",
        status: "open",
        paid_amount: "0.00",
        credited_amount: "0.00",
        settlement_status: "open",
        credit_notes: [],
      },
    ],
    next_after: null,
  };

  it("shows why the AI proposed nothing, above the amount-only candidates (2.8)", async () => {
    const refund = {
      ...unmatched,
      reference_text: "VAT REFUND FTA REF 57827",
      tasks: [
        {
          id: "t",
          title: "Unmatched payment",
          status: "open",
          reason: "No rule fired; candidates for a human",
          ai_reason: "AI: not a customer payment (refund); a person decides",
          candidates: [{ invoice_id: INV_A, number: "INV-2026-0016", open: "24050.00" }],
        },
      ],
    };
    fakeApi({ [`GET /api/v1/bank-lines/${LINE}`]: { body: refund } });
    wrap(<LineDetail lineId={LINE} />);
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent("AI: not a customer payment (refund); a person decides");
    const candidates = screen.getByText(/Candidates:/);
    // The warning comes first, so nobody reads the candidate before the AI's "no".
    expect(
      note.compareDocumentPosition(candidates) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("starts from the task's candidate and refuses more than the payment", async () => {
    const { calls } = fakeApi({ "GET /api/v1/invoices": { body: invoicePage } });
    wrap(<ReassignForm line={unmatched} onDone={vi.fn()} onCancel={vi.fn()} />);
    expect(await screen.findByLabelText("Amount 1")).toHaveValue("83100.00");
    const amount = screen.getByLabelText("Amount 1");
    await userEvent.clear(amount);
    await userEvent.type(amount, "83100.01");
    await userEvent.click(screen.getByRole("button", { name: "Save match for approval" }));
    expect(screen.getByRole("alert")).toHaveTextContent("more than the AED 83,100.00 left");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("sends the match with an Idempotency-Key", async () => {
    const done = vi.fn();
    const { calls } = fakeApi({
      "GET /api/v1/invoices": { body: invoicePage },
      [`POST /api/v1/bank-lines/${LINE}/match`]: {
        body: { proposal_id: PROPOSAL, status: "pending_review" },
      },
    });
    wrap(<ReassignForm line={unmatched} onDone={done} onCancel={vi.fn()} />);
    await screen.findByLabelText("Amount 1");
    await userEvent.type(screen.getByLabelText("Why (optional)"), "Arabic email says 0088");
    await userEvent.click(screen.getByRole("button", { name: "Save match for approval" }));
    await waitFor(() => {
      expect(done).toHaveBeenCalled();
    });
    const post = calls.find((c) => c.method === "POST");
    expect(post?.body).toEqual({
      allocations: [{ invoice_id: INV_A, amount: "83100.00" }],
      comment: "Arabic email says 0088",
    });
    expect(post?.headers.get("Idempotency-Key")).toBeTruthy();
  });
});
