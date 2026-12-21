/**
 * Staff MFA on screen (P3-22a, ADR-045), against a fake backend: a password leads to the code
 * step (never straight in), the code or a recovery code signs in, the first-time set-up shows
 * the key, the otpauth link and the 10 recovery codes and waits for "I saved them" and a code,
 * and a platform admin resets someone's MFA in two clicks.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { setStaffToken } from "../api/platform";
import { MfaStep, PlatformPage, StaffList } from "../pages/PlatformPage";
import { fakeApi, problem } from "./fakeApi";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
  setStaffToken(null);
});

const PENDING = "p".repeat(40); // a placeholder, not a real token
const KEY = "K".repeat(32); // a placeholder set-up key
const FIRST_CODE = "ABCDE-FGHJ2";
const CODES = [
  FIRST_CODE,
  ...Array.from({ length: 9 }, (_, i) => `ABCDE-FGHJ${"3456789AB".charAt(i)}`),
];
const SESSION = { access_token: "staff-session", token_type: "Bearer", expires_in: 900 };

describe("staff sign-in code step", () => {
  it("asks for the code after the password and only then signs in", async () => {
    const { calls } = fakeApi({
      "POST /api/v1/platform/auth/refresh": { status: 401, body: {} },
      "GET /api/v1/platform/status": { body: { needs_setup: false } },
      "POST /api/v1/platform/auth/login": {
        body: { mfa_token: PENDING, next_step: "verify", expires_in: 300 },
      },
      "POST /api/v1/platform/auth/mfa/verify": { body: SESSION },
      "GET /api/v1/platform/tenants": { body: { companies: [], currencies: ["AED"] } },
      "GET /api/v1/platform/staff": { status: 403, body: {} },
      "GET /api/v1/platform/mailbox": { status: 403, body: {} },
    });
    wrap(<PlatformPage />);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("E-mail"), "ops@cashflow.example");
    await user.type(screen.getByLabelText("Password"), "a-long-staff-password-1");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    const code = await screen.findByLabelText("Code from your authenticator app");
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    expect(screen.queryByRole("heading", { name: "Companies" })).not.toBeInTheDocument();
    await user.type(code, "123456");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Companies" })).toBeInTheDocument();
    const verify = calls.find((c) => c.path === "/api/v1/platform/auth/mfa/verify");
    expect(verify?.body).toEqual({ mfa_token: PENDING, code: "123456" });
    const tenants = calls.find((c) => c.path === "/api/v1/platform/tenants");
    expect(tenants?.headers.get("Authorization")).toBe("Bearer staff-session");
  });

  it("names a wrong code and offers a recovery code instead", async () => {
    const onSignedIn = vi.fn();
    const { calls } = fakeApi({
      "POST /api/v1/platform/auth/mfa/verify": problem(
        401,
        "invalid-code",
        "Wrong code",
        "The code is wrong or was already used. Wait for the next code.",
      ),
      "POST /api/v1/platform/auth/mfa/recover": { body: SESSION },
    });
    wrap(
      <MfaStep
        challenge={{ mfa_token: PENDING, next_step: "verify", expires_in: 300 }}
        onSignedIn={onSignedIn}
        onRestart={vi.fn()}
      />,
    );
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Code from your authenticator app"), "000000");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/wrong or was already used/);

    await user.click(screen.getByRole("button", { name: "Lost your phone? Use a recovery code" }));
    await user.type(screen.getByLabelText("Recovery code"), FIRST_CODE);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => {
      expect(onSignedIn).toHaveBeenCalled();
    });
    const recover = calls.find((c) => c.path === "/api/v1/platform/auth/mfa/recover");
    expect(recover?.body).toEqual({ mfa_token: PENDING, code: FIRST_CODE });
  });

  it("tells the person to sign in again when the 5 minutes are over", async () => {
    fakeApi({
      "POST /api/v1/platform/auth/mfa/verify": problem(401, "mfa-expired", "Sign in again"),
    });
    const onRestart = vi.fn();
    wrap(
      <MfaStep
        challenge={{ mfa_token: PENDING, next_step: "verify", expires_in: 300 }}
        onSignedIn={vi.fn()}
        onRestart={onRestart}
      />,
    );
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Code from your authenticator app"), "123456");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/more than 5 minutes/);
    await user.click(screen.getByRole("button", { name: "Back to sign in" }));
    expect(onRestart).toHaveBeenCalled();
  });
});

describe("authenticator set-up", () => {
  it("shows the key, the link and the recovery codes once, then confirms a code", async () => {
    const onSignedIn = vi.fn();
    const uri = `otpauth://totp/Cashflow%20Copilot:ops@cashflow.example?secret=${KEY}&issuer=Cashflow%20Copilot&algorithm=SHA1&digits=6&period=30`;
    const { calls } = fakeApi({
      "POST /api/v1/platform/auth/mfa/enrol/start": {
        body: { secret: KEY, otpauth_uri: uri, recovery_codes: CODES },
      },
      "POST /api/v1/platform/auth/mfa/enrol/confirm": { body: SESSION },
    });
    wrap(
      <MfaStep
        challenge={{ mfa_token: PENDING, next_step: "enrol", expires_in: 300 }}
        onSignedIn={onSignedIn}
        onRestart={vi.fn()}
      />,
    );
    const user = userEvent.setup();
    // Nothing is generated until the person asks (a reload never makes a second secret).
    expect(calls).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Show my set-up key" }));

    expect(await screen.findByLabelText("Set-up key")).toHaveValue(KEY);
    expect(screen.getByRole("link", { name: "open in the authenticator app" })).toHaveAttribute(
      "href",
      uri,
    );
    const listed = within(screen.getByRole("list", { name: "Recovery codes" })).getAllByRole(
      "listitem",
    );
    expect(listed.map((li) => li.textContent)).toEqual(CODES);

    const finish = screen.getByRole("button", { name: "Finish set-up and sign in" });
    await user.type(screen.getByLabelText("Code from the app"), "654321");
    expect(finish).toBeDisabled(); // not before "I saved the recovery codes"
    await user.click(screen.getByLabelText("I saved the recovery codes"));
    expect(finish).toBeEnabled();
    await user.click(finish);
    await waitFor(() => {
      expect(onSignedIn).toHaveBeenCalled();
    });
    const confirm = calls.find((c) => c.path === "/api/v1/platform/auth/mfa/enrol/confirm");
    expect(confirm?.body).toEqual({ mfa_token: PENDING, code: "654321" });
    expect(calls.filter((c) => c.path.endsWith("/enrol/start"))).toHaveLength(1);
  });
});

describe("staff list", () => {
  it("resets another staff member's MFA after a confirmation", async () => {
    setStaffToken("staff");
    const id = "33333333-3333-4333-8333-333333333333";
    const { calls } = fakeApi({
      "GET /api/v1/platform/staff": {
        body: {
          staff: [
            {
              user_id: id,
              email: "sup@cashflow.example",
              display_name: "Sup",
              role: "platform_support",
              is_active: true,
              mfa: "enrolled",
              mfa_enrolled_at: "2026-12-20T09:00:00Z",
            },
            {
              user_id: "44444444-4444-4444-8444-444444444444",
              email: "new@cashflow.example",
              display_name: "New",
              role: "platform_support",
              is_active: true,
              mfa: "not_enrolled",
              mfa_enrolled_at: null,
            },
          ],
        },
      },
      [`POST /api/v1/platform/staff/${id}/mfa-reset`]: { body: { was_enrolled: true } },
    });
    wrap(<StaffList />);
    const user = userEvent.setup();
    expect(await screen.findByText("Not set up yet")).toBeInTheDocument();
    // Only one button (getByRole fails on two): nothing to reset for someone without an app.
    await user.click(screen.getByRole("button", { name: "Reset MFA" }));
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Yes, reset" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/new authenticator app/);
    expect(calls.some((c) => c.path === `/api/v1/platform/staff/${id}/mfa-reset`)).toBe(true);
  });

  it("is hidden from platform support", async () => {
    setStaffToken("staff");
    fakeApi({
      "GET /api/v1/platform/staff": problem(403, "forbidden", "Not allowed"),
    });
    const { container } = wrap(<StaffList />);
    await waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
  });
});
