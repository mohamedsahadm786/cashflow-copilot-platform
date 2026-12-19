/**
 * Demo 4 finding 1 (2 Dec 2026): sign-in returns to the page that sent the person there
 * (the MCP consent screen above all), and only ever to one of our own pages: the open-redirect
 * negatives mirror the backend's `tests/unit/test_return_path.py`.
 */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { setAccessToken } from "../api/client";
import { ConsentPage } from "../pages/ConsentPage";
import { LoginPage } from "../pages/LoginPage";
import { afterSessionEnded, afterSignIn, safeReturnPath } from "../returnPath";
import { fakeApi } from "./fakeApi";

afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
});

const CONSENT = "/oauth/consent?request=sealed-abc_DEF-123";

describe("safeReturnPath", () => {
  it.each([
    CONSENT,
    "/dashboard",
    "/dashboard?as_of=2026-11-15",
    "/collections/1f0e5a8e-0000-4000-8000-000000000001",
    "/settings/bank-accounts",
    "/invoices?status=open",
  ])("keeps our own page %s", (path) => {
    expect(safeReturnPath(path)).toBe(path);
  });

  it.each([
    undefined,
    42,
    "",
    "dashboard",
    "https://evil.example/oauth/consent",
    "http://localhost:5173/dashboard",
    "javascript:alert(1)",
    "//evil.example/dashboard",
    "///evil.example",
    "/\\evil.example",
    "\\\\evil.example",
    "/dashboard\\..\\..\\evil",
    "/%2F%2Fevil.example",
    "/%2f%2fevil.example",
    "/%5Cevil.example",
    "/dashboard%2F..%2F..%2Flogin",
    "/%252F%252Fevil.example",
    "/dashboard/../login",
    "/\tevil.example",
    "/dashboard\r\nSet-Cookie: x=1",
    "/%0d%0aLocation: https://evil.example",
    "/login?next=/dashboard",
    "/api/v1/auth/logout",
    "/oauth/consentX",
    `/dashboard${"a".repeat(2048)}`,
  ])("drops %s", (path) => {
    expect(safeReturnPath(path)).toBeUndefined();
    expect(afterSignIn(path)).toBe("/");
  });

  it("after sign-in goes back to the consent request", () => {
    expect(afterSignIn(CONSENT)).toBe(CONSENT);
  });
});

describe("when the session ends", () => {
  it("the consent page keeps its request (it shows its own sign-in form)", () => {
    expect(afterSessionEnded(CONSENT)).toBeNull();
    expect(afterSessionEnded("/login?next=/dashboard")).toBeNull();
  });

  it("any other page goes to the login page, which comes back to it", () => {
    expect(afterSessionEnded("/collections/abc")).toEqual({ next: "/collections/abc" });
    expect(afterSessionEnded("//evil.example")).toEqual({});
  });
});

describe("SSO carries the return path through the provider", () => {
  it("the login page passes next to the SSO start, and drops a foreign one", async () => {
    const go = vi.fn();
    const { rerender } = render(<LoginPage onSignedIn={vi.fn()} go={go} next={CONSENT} />);
    await userEvent.type(screen.getByLabelText("Company code"), "rimalcrest");
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Microsoft" }));
    expect(go).toHaveBeenLastCalledWith(
      `/api/v1/auth/sso/entra/start?tenant=rimalcrest&next=${encodeURIComponent(CONSENT)}`,
    );
    rerender(<LoginPage onSignedIn={vi.fn()} go={go} next="https://evil.example/" />);
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Google" }));
    expect(go).toHaveBeenLastCalledWith("/api/v1/auth/sso/google/start?tenant=rimalcrest");
  });

  it("signed out on the consent page, SSO comes back to that consent request", async () => {
    fakeApi({ "POST /api/v1/auth/refresh": { status: 401, body: {} } });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const go = vi.fn();
    render(
      <QueryClientProvider client={client}>
        <ConsentPage request="sealed-abc_DEF-123" go={go} />
      </QueryClientProvider>,
    );
    await screen.findByRole("form", { name: "Sign in" });
    await userEvent.type(screen.getByLabelText("Company code"), "rimalcrest");
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Microsoft" }));
    expect(go).toHaveBeenCalledWith(
      `/api/v1/auth/sso/entra/start?tenant=rimalcrest&next=${encodeURIComponent(CONSENT)}`,
    );
  });
});
