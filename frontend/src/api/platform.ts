/**
 * The platform console's own API client (6.6c, ADR-043): our staff, never a tenant.
 *
 * Its session is separate from the tenant app's on purpose: another access token (audience
 * `cashflow-platform`, in memory only) and another refresh cookie
 * (`__Secure-platform-refresh`, path `/api/v1/platform/auth`), so signing in here never
 * signs anyone into a company and the tenant pages never send a staff token.
 */
import createClient from "openapi-fetch";

import type { paths } from "./schema";
import { fetchWithDeadline, type Schemas } from "./client";

let staffToken: string | null = null;

export function isStaffSignedIn(): boolean {
  return staffToken !== null;
}

let refreshing: Promise<boolean> | null = null;

/** Trade the platform refresh cookie for a new staff token (one request at a time). */
export function refreshStaff(): Promise<boolean> {
  refreshing ??= (async () => {
    try {
      const r = await fetchWithDeadline(
        new Request(`${globalThis.location.origin}/api/v1/platform/auth/refresh`, {
          method: "POST",
          credentials: "same-origin",
        }),
      );
      if (!r.ok) {
        staffToken = null;
        return false;
      }
      staffToken = ((await r.json()) as Schemas["TokenResponse"]).access_token;
      return true;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

async function staffFetch(request: Request): Promise<Response> {
  const retry = request.clone();
  const send = (req: Request) => {
    if (staffToken) req.headers.set("Authorization", `Bearer ${staffToken}`);
    return fetchWithDeadline(req);
  };
  const response = await send(request);
  if (response.status !== 401 || request.url.includes("/platform/auth/")) return response;
  return (await refreshStaff()) ? send(retry) : response;
}

export const platformApi = createClient<paths>({
  baseUrl: globalThis.location.origin,
  fetch: staffFetch,
});

export function setStaffToken(token: string | null): void {
  staffToken = token;
}

export async function staffLogout(): Promise<void> {
  await platformApi.POST("/api/v1/platform/auth/logout");
  staffToken = null;
}
