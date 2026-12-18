/**
 * Where sign-in returns to (Demo 4 finding 1, 2 Dec 2026).
 *
 * Claude Code opened `/api/v1/oauth/authorize` → our consent page → not signed in → the
 * session listener sent the browser to `/login` → after signing in it landed on the
 * dashboard, and the consent request was lost. Now the page that sends someone to sign in
 * passes its own path as `?next=`, and sign-in (password or SSO) goes back there.
 *
 * `next` comes from the URL, so anyone can craft it: an **open redirect** risk (CWE-601).
 * Only a relative path to one of our own pages passes; the backend applies the same rule
 * (`backend/src/cashflow/auth/return_path.py`) to the SSO start.
 */

const MAX_LENGTH = 2048;

/** The pages a sign-in may return to (first path segment). Not /login, not /api. */
export const RETURN_PAGES: readonly string[] = [
  "/oauth/consent",
  "/dashboard",
  "/queue",
  "/invoices",
  "/disputes",
  "/inbox",
  "/collections",
  "/audit",
  "/settings",
];

// Control characters, whitespace and backslashes (browsers treat "\" like "/").
// eslint-disable-next-line no-control-regex -- matching control characters is the point
const BAD_CHARS = /[\u0000- \u007f\\]/;
// An encoded "/", "\", "%" (double encoding) or control character.
const BAD_ESCAPES = /%(2f|5c|25|0[0-9a-f]|1[0-9a-f]|7f)/i;

/** `raw` if it is a relative path to one of our own pages; otherwise undefined. */
export function safeReturnPath(raw: unknown): string | undefined {
  if (typeof raw !== "string" || raw === "" || raw.length > MAX_LENGTH) return undefined;
  if (!raw.startsWith("/") || raw.startsWith("//")) return undefined;
  if (BAD_CHARS.test(raw) || BAD_ESCAPES.test(raw)) return undefined;
  const base = "https://same-origin.invalid";
  let parsed: URL;
  try {
    parsed = new URL(raw, base);
  } catch {
    return undefined;
  }
  if (parsed.origin !== base) return undefined;
  const path = raw.split(/[?#]/, 1)[0] ?? "";
  if (`${path}/`.includes("/../") || `${path}/`.includes("/./")) return undefined;
  if (!RETURN_PAGES.some((p) => path === p || path.startsWith(`${p}/`))) return undefined;
  return raw;
}

/**
 * The session ended (sign-out, or a refresh that failed) while on `current` (path + search):
 * where to send the browser. `null` = stay: the login page itself, and the OAuth consent
 * page, which shows its own sign-in form and must keep its `?request=`.
 */
export function afterSessionEnded(current: string): { next?: string } | null {
  const path = current.split(/[?#]/, 1)[0] ?? "";
  // 6.6c: an invitation page (its own one-time link) and the platform console (our staff's
  // separate session) stay where they are too; 6.6d: so does a password-reset page.
  if (
    path === "/login" ||
    path === "/oauth/consent" ||
    path === "/invite" ||
    path === "/reset-password" ||
    path === "/platform" ||
    path.startsWith("/platform/")
  ) {
    return null;
  }
  const next = safeReturnPath(current);
  return next === undefined ? {} : { next };
}

/** After sign-in: back to `next` when it is one of our own pages, else "/" (the role's
 *  landing page). */
export function afterSignIn(next: unknown): string {
  return safeReturnPath(next) ?? "/";
}
