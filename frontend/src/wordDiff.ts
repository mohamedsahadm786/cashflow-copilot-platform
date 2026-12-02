/**
 * A word-level diff of a person's edit (Demo 4 finding 4, 2 Dec 2026): the approver sees
 * what the editor changed in the drafted text. Plain text only: the parts are rendered as
 * React text nodes (never HTML), so an edit can't inject markup.
 *
 *   wordDiff("help resolve it.", "help resolve it. please contact us")
 *   → [{kind: "same", text: "help resolve it."}, {kind: "added", text: " please contact us"}]
 *
 * Tokens are words and the whitespace between them. Common head and tail are trimmed first;
 * the middle is a longest-common-subsequence diff, or (if it is huge) one removed + one
 * added part, which is still correct, only coarser.
 */

export interface DiffPart {
  kind: "same" | "added" | "removed";
  text: string;
}

const MAX_CELLS = 4_000_000; // the LCS table: 4M cells ≈ 16 MB of Uint32 at most

function tokens(text: string): string[] {
  return text.split(/(\s+)/).filter((t) => t !== "");
}

function push(out: DiffPart[], kind: DiffPart["kind"], text: string): void {
  if (text === "") return;
  const last = out[out.length - 1];
  if (last?.kind === kind) last.text += text;
  else out.push({ kind, text });
}

export function wordDiff(before: string, after: string): DiffPart[] {
  const a = tokens(before);
  const b = tokens(after);
  let head = 0;
  while (head < a.length && head < b.length && a[head] === b[head]) head++;
  let tail = 0;
  while (
    tail < a.length - head &&
    tail < b.length - head &&
    a[a.length - 1 - tail] === b[b.length - 1 - tail]
  )
    tail++;
  const out: DiffPart[] = [];
  push(out, "same", a.slice(0, head).join(""));
  const ma = a.slice(head, a.length - tail);
  const mb = b.slice(head, b.length - tail);
  if (ma.length * mb.length > MAX_CELLS) {
    push(out, "removed", ma.join(""));
    push(out, "added", mb.join(""));
  } else {
    const n = ma.length;
    const m = mb.length;
    // lcs[i][j] = the LCS length of ma[i:] and mb[j:], in one flat array.
    const lcs = new Uint32Array((n + 1) * (m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        lcs[i * (m + 1) + j] =
          ma[i] === mb[j]
            ? (lcs[(i + 1) * (m + 1) + j + 1] ?? 0) + 1
            : Math.max(lcs[(i + 1) * (m + 1) + j] ?? 0, lcs[i * (m + 1) + j + 1] ?? 0);
      }
    }
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (ma[i] === mb[j]) {
        push(out, "same", ma[i] ?? "");
        i++;
        j++;
      } else if ((lcs[(i + 1) * (m + 1) + j] ?? 0) >= (lcs[i * (m + 1) + j + 1] ?? 0)) {
        push(out, "removed", ma[i] ?? "");
        i++;
      } else {
        push(out, "added", mb[j] ?? "");
        j++;
      }
    }
    push(out, "removed", ma.slice(i).join(""));
    push(out, "added", mb.slice(j).join(""));
  }
  push(out, "same", a.slice(a.length - tail).join(""));
  return out;
}
