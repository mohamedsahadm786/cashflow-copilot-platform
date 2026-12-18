/**
 * The MCP consent screen (phase 4.4), against a fake backend: what the person is shown
 * (client, who they are, scopes, the redirect host and the localhost warning, a scope the
 * role can't use), Allow and Deny each going back to the client, and an expired request.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type Schemas, setAccessToken } from "../api/client";
import { ConsentPage } from "../pages/ConsentPage";
import { fakeApi, problem } from "./fakeApi";

const REQUEST = "sealed-request-abcdefghij";

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function details(
  role: string,
  proposeAllowed: boolean,
  appAllowed = true,
): Schemas["ConsentDetails"] {
  return {
    client_id: "cashflow-claude-code",
    client_name: "Claude Code",
    app: "claude-code",
    app_name: "Claude Code",
    app_allowed: appAllowed,
    redirect_uri: "http://localhost:8721/callback",
    redirect_host: "localhost:8721",
    redirect_is_local: true,
    resource: "http://localhost:8001/mcp",
    scopes: [
      { name: "mcp:read", description: "Read your receivables", allowed_for_role: true },
      {
        name: "mcp:propose",
        description: "Ask for a reminder draft",
        allowed_for_role: proposeAllowed,
      },
    ],
    user_name: "Omar Haddad",
    user_email: "omar@example.ae",
    role,
    tenant_name: "Rimalcrest Distribution LLC",
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  setAccessToken(null);
});

describe("MCP consent", () => {
  it("shows who, what and where, and Allow goes back to the client", async () => {
    setAccessToken("token");
    const back = "http://localhost:8721/callback?code=c1&state=s&iss=http%3A%2F%2Flocalhost%3A8000";
    const { calls } = fakeApi({
      "GET /api/v1/oauth/consent": { body: details("controller", true) },
      "POST /api/v1/oauth/consent": { body: { redirect_to: back } },
    });
    const go = vi.fn();
    wrap(<ConsentPage request={REQUEST} go={go} />);
    expect(await screen.findByText("Claude Code wants to access your receivables")).toBeTruthy();
    expect(screen.getByText("Omar Haddad")).toBeTruthy();
    expect(screen.getByText("localhost:8721")).toBeTruthy();
    expect(screen.getByText(/a program on this computer/)).toBeTruthy();
    expect(screen.queryByText(/the assistant will be refused/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Allow" }));
    expect(go).toHaveBeenCalledWith(back);
    const post = calls.find((c) => c.method === "POST");
    expect(post?.body).toEqual({ request: REQUEST, allow: true });
  });

  it("Deny sends allow=false, and a viewer is told propose won't work", async () => {
    setAccessToken("token");
    const { calls } = fakeApi({
      "GET /api/v1/oauth/consent": { body: details("viewer", false) },
      "POST /api/v1/oauth/consent": {
        body: { redirect_to: "http://localhost:8721/callback?error=access_denied" },
      },
    });
    const go = vi.fn();
    wrap(<ConsentPage request={REQUEST} go={go} />);
    expect(await screen.findByText(/Your role \(viewer\) can't do this/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Deny" }));
    expect(go).toHaveBeenCalledWith("http://localhost:8721/callback?error=access_denied");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      request: REQUEST,
      allow: false,
    });
  });

  it("says when the company switched the app off (6.6c)", async () => {
    setAccessToken("token");
    fakeApi({ "GET /api/v1/oauth/consent": { body: details("controller", true, false) } });
    wrap(<ConsentPage request={REQUEST} />);
    expect((await screen.findByRole("alert")).textContent).toMatch(
      /Claude Code is switched off for Rimalcrest Distribution LLC/,
    );
  });

  it("an expired request says to start again", async () => {
    setAccessToken("token");
    fakeApi({
      "GET /api/v1/oauth/consent": problem(
        400,
        "invalid-request",
        "Invalid authorization request",
        "the authorization request expired; start again",
      ),
    });
    wrap(<ConsentPage request={REQUEST} />);
    expect((await screen.findByRole("alert")).textContent).toMatch(/expired/);
  });

  it("asks a signed-out person to sign in first", async () => {
    fakeApi({ "POST /api/v1/auth/refresh": { status: 401, body: {} } });
    wrap(<ConsentPage request={REQUEST} />);
    expect(await screen.findByRole("form", { name: "Sign in" })).toBeTruthy();
  });
});
