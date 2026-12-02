/** Demo 4 finding 4: the word diff an approver sees. */
import { describe, expect, it } from "vitest";

import { wordDiff } from "../wordDiff";

function rebuild(parts: ReturnType<typeof wordDiff>, skip: "added" | "removed"): string {
  return parts
    .filter((p) => p.kind !== skip)
    .map((p) => p.text)
    .join("");
}

describe("wordDiff", () => {
  it("finds the doubled sentence of the walkthrough", () => {
    const before = "help resolve it. Thank you.";
    const after = "help resolve it. please contact us to help resolve it. Thank you.";
    const parts = wordDiff(before, after);
    expect(parts.filter((p) => p.kind === "removed")).toEqual([]);
    expect(rebuild(parts, "removed")).toBe(after);
    expect(rebuild(parts, "added")).toBe(before);
    expect(
      parts
        .filter((p) => p.kind === "added")
        .map((p) => p.text)
        .join(""),
    ).toContain("please contact us to");
  });

  it("marks a changed word as removed + added and keeps the rest", () => {
    expect(wordDiff("AED 24,085.00 due", "AED 20,000.00 due")).toEqual([
      { kind: "same", text: "AED " },
      { kind: "removed", text: "24,085.00" },
      { kind: "added", text: "20,000.00" },
      { kind: "same", text: " due" },
    ]);
  });

  it("is empty-safe and identity-safe", () => {
    expect(wordDiff("", "")).toEqual([]);
    expect(wordDiff("same text", "same text")).toEqual([{ kind: "same", text: "same text" }]);
    expect(wordDiff("", "new")).toEqual([{ kind: "added", text: "new" }]);
  });

  it("rebuilds both texts exactly, Arabic included", () => {
    const a = "عميلنا العزيز،\n\nأصدرنا إشعاراً دائناً.";
    const b = "عميلنا العزيز،\n\nأصدرنا اليوم إشعاراً دائناً.";
    const parts = wordDiff(a, b);
    expect(rebuild(parts, "added")).toBe(a);
    expect(rebuild(parts, "removed")).toBe(b);
  });
});
