import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, fetchWithDeadline, REQUEST_TIMEOUT_MS, withDeadline } from "../api/client";

/** P1-01 (19 Dec 2026 live): a request that never answers must not leave a page on
 *  "Loading…" forever: it fails after the deadline with a message the page can show. */
describe("request deadline", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("a request that never answers fails after 30 s with a clear message", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_req: Request, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(init.signal?.reason as Error);
            });
          }),
      ),
    );
    const pending = fetchWithDeadline(new Request("http://localhost/api/v1/disputes"));
    const assertion = expect(pending).rejects.toSatisfy(
      (e: unknown) =>
        e instanceof ApiError &&
        e.message === "The server took too long to answer. Try again." &&
        e.problem.status === 0,
    );
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    await assertion;
  });

  it("a normal answer clears the timer and comes back unchanged", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response("{}", { status: 200 }))),
    );
    const r = await fetchWithDeadline(new Request("http://localhost/api/v1/disputes"));
    expect(r.status).toBe(200);
  });

  it("the caller's own abort still wins (not reported as a timeout)", () => {
    const caller = new AbortController();
    const d = withDeadline(caller.signal, 60_000);
    caller.abort(new DOMException("cancelled", "AbortError"));
    expect(d.signal.aborted).toBe(true);
    expect((d.signal.reason as DOMException).name).toBe("AbortError");
    d.done();
  });
});
