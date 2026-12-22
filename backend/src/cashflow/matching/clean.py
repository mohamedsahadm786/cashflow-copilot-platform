"""Cleaning the inputs of cash matching (docs/BLUEPRINT.md 8.1). Pure functions, no I/O.

    find_invoice_refs("ADHG PART PMT INV 2026 0073", r"INV-\\d{4}-\\d{4}")
        -> InvoiceRefs(numbers=("INV-2026-0073",), short_serials=())
    find_payer("TT TRF - Gulf Stars Trading - INV-2026-0015", None, customers)
        -> PayerMatch(exact=<Gulf Stars>, candidates=())

**Invoice numbers.** Customers and banks type them in many ways. Exact matches of the
tenant's `invoice_number_pattern` always count. For the usual `PREFIX sep YYYY sep NNNN`
shape (`sep` one of `-`, `/`, `.`: the default `INV-\\d{4}-\\d{4}`, Odoo's
`INV/\\d{4}/\\d{5}`) the broken forms count too, read in the tenant's own form (P2-17,
`cashflow.invoices.numbering`). For the default:

| In the bank text | Read as |
|---|---|
| `INV 2026 0073`, `INV20260073`, `inv/2026/0073` | `INV-2026-0073` |
| `INV-2026-0053/0054` | `INV-2026-0053` and `INV-2026-0054` |
| `2026-0042` | `INV-2026-0042` |
| `INV0094` (no year) | a **short serial** `0094`: counts if exactly one invoice ends in it |

For `INV/\\d{4}/\\d{5}`: `INV 2026 00001`, `inv-2026-00001`, `INV202600001` → `INV/2026/00001`.

**Payer.** MT940 and the corpus CSV have no payer field, so the name is looked for in the
reference text too. Both sides are normalised the same way (`normalise_name`). A customer's
name or alias appearing as whole words, spacing ignored (`ALRAHMA` = `Al Rahma`), is an
**exact** payer. A trigram similarity of 0.6 or more is a **candidate only**: never enough
for a rule to fire (8.1).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from cashflow.invoices.numbering import tenant_shape, token_regex

# Longer bank texts are cut before any regex runs: the tenant's pattern is a regex the
# tenant wrote, and a pathological one on a long text could take seconds. An MT940 :86:
# holds at most 6 x 65 characters; camt.053 is similar.
MAX_TEXT = 1000

FUZZY_CANDIDATE = 0.6  # BLUEPRINT 8.1

_LEGAL_WORDS = frozenset(
    {
        "llc", "l", "c", "fze", "fzco", "fzc", "fz", "co", "ltd", "limited", "est", "pjsc",
        "psc", "trading",
    }
)  # fmt: skip


def normalise_name(name: str) -> str:
    """`"Al Noor Medical Supplies L.L.C."` → `"al noor medical supplies"`. Lower case, `&` →
    `and`, punctuation out, legal-form words (LLC, FZE, Est, Trading, ...) out, single
    spaces. Never empty: a name made only of legal words keeps them."""
    words = re.sub(r"[^\w]+", " ", name.casefold().replace("&", " and ")).split()
    kept = [w for w in words if w not in _LEGAL_WORDS]
    return " ".join(kept or words)


# ------------------------------------------------------------------ invoice numbers


@dataclass(frozen=True, slots=True)
class InvoiceRefs:
    numbers: tuple[str, ...]  # canonical numbers, in the order they appear, no repeats
    short_serials: tuple[str, ...]  # "0094" from "INV0094": the caller resolves them

    def __bool__(self) -> bool:
        return bool(self.numbers or self.short_serials)


def find_invoice_refs(text: str | None, pattern: str) -> InvoiceRefs:
    """The invoice numbers in a bank text, each as the tenant's canonical number. The variants
    are the tenant format's own (`cashflow.invoices.numbering.Shape`: its prefix, its serial
    length, its separator in the canonical number)."""
    upper = (text or "")[:MAX_TEXT].upper()
    found: list[str] = []

    def keep(number: str) -> None:
        if number not in found:
            found.append(number)

    # Whole tokens only: INV-2026-00421 is not INV-2026-0042.
    for m in token_regex(pattern).finditer(upper):
        keep(m.group(0))
    shape = tenant_shape(pattern)
    if shape is None:  # a tenant pattern of another shape: exact matches only
        return InvoiceRefs(tuple(found), ())

    # Every reading blanks out what it used, so a later, looser one can't read it again.
    rest = list(upper)
    for m in shape.full.finditer(upper):
        year = m.group(1)
        keep(shape.number(year, m.group(2)))
        for more in re.findall(r"\d+", m.group(3)):
            keep(shape.number(year, more))
        rest[m.start() : m.end()] = " " * (m.end() - m.start())
    blanked = "".join(rest)

    for m in shape.no_prefix.finditer(blanked):
        keep(shape.number(m.group(1), m.group(2)))
    blanked = shape.no_prefix.sub(lambda m: " " * len(m.group(0)), blanked)

    shorts: list[str] = []
    for m in shape.short.finditer(blanked):
        if m.group(1) not in shorts:
            shorts.append(m.group(1))
    return InvoiceRefs(tuple(found), tuple(shorts))


# ------------------------------------------------------------------ payer


@dataclass(frozen=True, slots=True)
class CustomerNames:
    customer_id: uuid.UUID
    names: tuple[str, ...]  # the name and every alias, as written; normalised here

    @classmethod
    def of(cls, customer_id: uuid.UUID, name: str, aliases: Iterable[str]) -> CustomerNames:
        return cls(customer_id, (name, *aliases))


@dataclass(frozen=True, slots=True)
class PayerMatch:
    exact: uuid.UUID | None  # exactly one customer's name or alias is in the text
    candidates: tuple[uuid.UUID, ...]  # fuzzy look-alikes (and exact ones, when several)


def trigrams(text: str) -> frozenset[str]:
    """pg_trgm's trigrams: each word padded with two spaces in front and one behind."""
    out: set[str] = set()
    for word in re.findall(r"[^\W_]+", text.casefold()):
        padded = f"  {word} "
        out.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return frozenset(out)


def similarity(a: str, b: str) -> float:
    """pg_trgm's `similarity()`: shared trigrams / all trigrams of the two texts."""
    ta, tb = trigrams(a), trigrams(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _windows(words: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for i in range(max(len(words) - size + 1, 0)):
        yield words[i : i + size]


def _contains(text_words: Sequence[str], name: str) -> bool:
    """The name's words appear together in the text, spacing ignored: "alrahma foodstuff"
    contains "al rahma foodstuff" (same letters, a window of 1 to n+1 words)."""
    target = name.replace(" ", "")
    n = len(name.split())
    return any("".join(w) == target for size in range(1, n + 2) for w in _windows(text_words, size))


def _best_similarity(text_words: Sequence[str], name: str) -> float:
    """Like pg_trgm's `word_similarity()`: the name against the closest stretch of the text
    of about its length, so the rest of the reference doesn't dilute the score."""
    n = len(name.split())
    return max(
        (
            similarity(name, " ".join(w))
            for size in range(max(n - 1, 1), n + 2)
            for w in _windows(text_words, size)
        ),
        default=0.0,
    )


def find_payer(
    reference_text: str | None, payer_name: str | None, customers: Iterable[CustomerNames]
) -> PayerMatch:
    text = " ".join(t for t in (payer_name, reference_text) if t)[:MAX_TEXT]
    words = normalise_name(text).split() if text.strip() else []
    exact: list[uuid.UUID] = []
    fuzzy: list[uuid.UUID] = []
    for c in customers:
        names = {normalise_name(n) for n in c.names if n.strip()}
        if any(_contains(words, n) for n in names):
            exact.append(c.customer_id)
        elif any(_best_similarity(words, n) >= FUZZY_CANDIDATE for n in names):
            fuzzy.append(c.customer_id)
    if len(exact) == 1:
        return PayerMatch(exact[0], tuple(fuzzy))
    # Two customers named in one payment: don't pick one.
    return PayerMatch(None, (*exact, *fuzzy))
