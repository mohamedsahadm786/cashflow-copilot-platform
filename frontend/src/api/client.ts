/**
 * The one API client: typed from the backend's OpenAPI document (`make openapi`).
 *
 * Tokens (BLUEPRINT 12):
 * - the access token (15 min) lives **in memory only**, never in localStorage, where any
 *   injected script could read it;
 * - the refresh token is an HttpOnly cookie the page can't see; `refresh()` trades it for a
 *   new access token (rotation + reuse detection happen on the server);
 * - a 401 on any call → one refresh → the call is retried once; a failed refresh means the
 *   session is over and the app shows the login page.
 */
import createClient from "openapi-fetch";

import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

export interface Problem {
  type: string;
  title: string;
  status: number;
  detail?: string | null;
  trace_id?: string;
}

/** An error the API answered with (problem+json): its `slug` says what went wrong. */
export class ApiError extends Error {
  readonly slug: string;
  constructor(readonly problem: Problem) {
    super(problem.detail ?? problem.title);
    this.slug = problem.type.split("/").pop() ?? "error";
  }
}

/** P1-01 (19 Dec 2026 live test): a request that never answered left a page on "Loading…"
 *  until F5. Every call now has a deadline: CloudFront's default origin response timeout is
 *  30 s (AWS CloudFront developer guide, "Response timeout"), so nothing legitimate takes
 *  longer. The caller's own abort (e.g. React Query cancelling) still wins. */
export const REQUEST_TIMEOUT_MS = 30_000;

export function withDeadline(
  base: AbortSignal | null | undefined,
  ms: number = REQUEST_TIMEOUT_MS,
): { signal: AbortSignal; done: () => void } {
  const controller = new AbortController();
  const timer = setTimeout(() => {
    controller.abort(new DOMException("The request timed out", "TimeoutError"));
  }, ms);
  if (base) {
    if (base.aborted) controller.abort(base.reason);
    else
      base.addEventListener(
        "abort",
        () => {
          controller.abort(base.reason);
        },
        { once: true },
      );
  }
  return {
    signal: controller.signal,
    done: () => {
      clearTimeout(timer);
    },
  };
}

/** fetch with the deadline; a timeout becomes an ApiError the page can show with "Try again". */
export async function fetchWithDeadline(req: Request): Promise<Response> {
  const d = withDeadline(req.signal);
  try {
    return await fetch(req, { signal: d.signal });
  } catch (err) {
    if (
      d.signal.aborted &&
      (d.signal.reason as DOMException | undefined)?.name === "TimeoutError"
    ) {
      throw new ApiError({
        type: "about:blank",
        title: "Timed out",
        status: 0,
        detail: "The server took too long to answer. Try again.",
      });
    }
    throw err;
  } finally {
    d.done();
  }
}

let accessToken: string | null = null;
const listeners = new Set<(signedIn: boolean) => void>();

export function setAccessToken(token: string | null): void {
  accessToken = token;
  listeners.forEach((l) => {
    l(token !== null);
  });
}

export function onSessionChange(listener: (signedIn: boolean) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function isSignedIn(): boolean {
  return accessToken !== null;
}

const REFRESH_RETRIES = 2;
const MAX_RETRY_WAIT_MS = 10_000;

function postRefresh(): Promise<Response> {
  return fetchWithDeadline(
    new Request(`${globalThis.location.origin}/api/v1/auth/refresh`, {
      method: "POST",
      credentials: "same-origin",
    }),
  );
}

function isTransient(status: number): boolean {
  return status === 429 || status >= 500;
}

/** Retry-After in seconds (RFC 9110), capped; 1 s when absent or not a number. */
function retryAfterMs(r: Response): number {
  const seconds = Number(r.headers.get("Retry-After"));
  if (!Number.isFinite(seconds) || seconds < 0) return 1000;
  return Math.min(seconds * 1000, MAX_RETRY_WAIT_MS);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

let refreshing: Promise<boolean> | null = null;

/** Trade the refresh cookie for a new access token. Concurrent callers share one request:
 *  two refreshes with the same cookie would look like token theft (reuse detection). */
export function refresh(): Promise<boolean> {
  refreshing ??= (async () => {
    try {
      let r = await postRefresh();
      // A 429 (L4: 10 refreshes a minute per user, e.g. many quick reloads) or a 5xx is
      // "not now", not "signed out": the cookie is still valid. Wait as the server says
      // (capped) and try again; only a 401 or repeated failure ends the session. Found in the
      // 6.2a live run (6 Dec 2026): eleven F5s in five seconds signed the user out.
      for (let attempt = 0; attempt < REFRESH_RETRIES && isTransient(r.status); attempt++) {
        await sleep(retryAfterMs(r));
        r = await postRefresh();
      }
      if (!r.ok) {
        setAccessToken(null);
        return false;
      }
      const body = (await r.json()) as Schemas["TokenResponse"];
      setAccessToken(body.access_token);
      return true;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

async function authFetch(request: Request): Promise<Response> {
  const retry = request.clone();
  const send = (req: Request) => {
    if (accessToken) req.headers.set("Authorization", `Bearer ${accessToken}`);
    return fetchWithDeadline(req);
  };
  const response = await send(request);
  if (response.status !== 401 || request.url.includes("/auth/")) return response;
  return (await refresh()) ? send(retry) : response;
}

// Same origin as the page (the dev server proxies /api; in production one host serves both).
const origin = globalThis.location.origin;

export const api = createClient<paths>({ baseUrl: origin, fetch: authFetch });

/** Unwrap an openapi-fetch result: the data, or an `ApiError` with the problem. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || result.data === undefined) {
    const p = result.error as Partial<Problem> | undefined;
    throw new ApiError({
      type: p?.type ?? "about:blank",
      title: p?.title ?? result.response.statusText,
      status: p?.status ?? result.response.status,
      detail: p?.detail ?? null,
    });
  }
  return result.data;
}

/** One key per user action; a retry of the same action reuses it (BLUEPRINT 11.3). */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

export async function login(tenant: string, email: string, password: string): Promise<void> {
  const body = unwrap(await api.POST("/api/v1/auth/login", { body: { tenant, email, password } }));
  setAccessToken(body.access_token);
}

export async function logout(): Promise<void> {
  await api.POST("/api/v1/auth/logout");
  setAccessToken(null);
}
