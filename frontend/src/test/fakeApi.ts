import { vi } from "vitest";

export interface Call {
  method: string;
  path: string;
  headers: Headers;
  body: unknown;
}

interface ReplyValue {
  status?: number;
  body?: unknown;
  headers?: Record<string, string>;
}
type Reply = ReplyValue | ((call: Call) => ReplyValue);

/** A fake backend for component tests: `"POST /api/v1/auth/login": {status, body}`. Every
 *  request is recorded in `calls`; an unknown route fails the test loudly. */
export function fakeApi(routes: Record<string, Reply>) {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(input, init);
    const url = new URL(req.url);
    const text = req.method === "GET" ? "" : await req.text();
    const call: Call = {
      method: req.method,
      path: url.pathname + url.search,
      headers: req.headers,
      body: text ? parse(text) : undefined,
    };
    calls.push(call);
    const key = Object.keys(routes).find((k) => {
      const [m, p] = k.split(" ");
      return m === call.method && (p === url.pathname || p === call.path);
    });
    if (key === undefined) throw new Error(`no fake route for ${call.method} ${call.path}`);
    const route = routes[key];
    const reply = typeof route === "function" ? route(call) : (route ?? {});
    const status = reply.status ?? 200;
    const isProblem = status >= 400;
    return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), {
      status,
      headers: {
        "Content-Type": isProblem ? "application/problem+json" : "application/json",
        ...reply.headers,
      },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

export function problem(status: number, slug: string, title: string, detail?: string) {
  return {
    status,
    body: { type: `https://cashflow.ae/errors/${slug}`, title, status, detail: detail ?? null },
  };
}

/** JSON bodies are parsed; anything else (an uploaded file) is kept as text. */
function parse(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

/** The server's role → permission table (backend cashflow/auth/permissions.py, ROLE_PERMISSIONS),
 *  for /me fixtures (P1-07). backend/tests/integration/test_approvals.py holds /me to the table. */
export const ROLE_PERMISSIONS: Record<string, string[]> = {
  viewer: ["read_data"],
  analyst: ["approve", "read_data", "upload_and_match"],
  controller: [
    "approve",
    "manage_documents",
    "read_audit",
    "read_data",
    "read_limits",
    "release_sales_hold",
    "upload_and_match",
  ],
  tenant_admin: [
    "approve",
    "manage_documents",
    "manage_tenant",
    "read_audit",
    "read_data",
    "read_limits",
    "release_sales_hold",
  ],
};
