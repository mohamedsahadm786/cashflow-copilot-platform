"""Bounded subset-sum: which 2-5 of a customer's open invoices add up to a payment exactly?
(docs/BLUEPRINT.md 8.2, rule R6.)

    exact_combinations([("A", 100), ("B", 250), ("C", 150)], 250)
        -> [("A", "C")]      (B alone is 250 too, but one invoice is rule R5, not R6)

**Why bounded.** Subset-sum is NP-complete: with n invoices there are 2^n subsets. The
limits from 8.2 keep it small and predictable: only that customer's **oldest 30** open
invoices (customers pay old invoices first), groups of **2 to 5**. That is at most
C(30,2) + ... + C(30,5) = 174,406 groups, and the search below visits far fewer.

**How.** Amounts are whole fils (cents) as `int`, so there is no rounding at all. The
invoices are sorted from small to large and tried depth-first; a branch stops as soon as

- the running total plus the next (smallest remaining) invoice is already over the target:
  every later invoice is bigger, so nothing on this branch can fit;
- even the largest invoices that are left can't reach the target in the sizes still allowed.

**Stops at `max_found`.** The caller only needs to know "exactly one" or "more than one":
two exact groups mean the payment is ambiguous and a human (or, from 2.4, the AI step)
chooses. So the search stops at the second one.
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence

MAX_INVOICES = 30
MIN_SIZE = 2
MAX_SIZE = 5


def exact_combinations[K: Hashable](
    items: Sequence[tuple[K, int]],
    target: int,
    *,
    min_size: int = MIN_SIZE,
    max_size: int = MAX_SIZE,
    max_found: int = 2,
) -> list[tuple[K, ...]]:
    """Groups of `min_size`..`max_size` items whose amounts sum to `target` exactly.

    `items` are (key, amount in fils), amounts > 0; the caller has already cut them to the
    oldest 30. Returns at most `max_found` groups, each in ascending-amount order."""
    if target <= 0 or max_found <= 0:
        return []
    ordered = sorted(items, key=lambda kv: kv[1])
    amounts = [a for _, a in ordered]
    n = len(ordered)
    # suffix_top[i][k] = the sum of the k largest amounts among ordered[i:]
    suffix_top = [[0] * (max_size + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        rest = amounts[i:]
        for k in range(1, max_size + 1):
            suffix_top[i][k] = sum(rest[-k:]) if k <= len(rest) else sum(rest)

    found: list[tuple[K, ...]] = []
    chosen: list[int] = []

    def search(start: int, total: int) -> None:
        if len(found) >= max_found:
            return
        size = len(chosen)
        if total == target and size >= min_size:
            found.append(tuple(ordered[i][0] for i in chosen))
            return
        if size == max_size:
            return
        left = max_size - size
        if total + suffix_top[start][left] < target:
            return  # even the biggest ones left can't reach it
        for i in range(start, n):
            if total + amounts[i] > target:
                return  # sorted: every later one is bigger
            chosen.append(i)
            search(i + 1, total + amounts[i])
            chosen.pop()
            if len(found) >= max_found:
                return

    search(0, 0)
    return found
