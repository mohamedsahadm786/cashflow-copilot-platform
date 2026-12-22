"""Each company's own invoice number format (fix list P2-17). Pure functions, no I/O.

    infer_pattern(["INV/2026/00001", "INV/2026/00002"])   -> r"INV/\\d{4}/\\d{5}"
    pattern_problem(r"(?=x)INV")                          -> "no lookarounds, groups with (?…) …"
    numbers_in("re: inv/2026/00007 and INV/2026/00008", r"INV/\\d{4}/\\d{5}")
                                                          -> ["INV/2026/00007", "INV/2026/00008"]
    normalise_to_tenant("inv 2026 00007", r"INV/\\d{4}/\\d{5}") -> "INV/2026/00007"

**The format** is `tenants.invoice_number_pattern`, a regular expression one whole invoice
number must fit (`INV-\\d{4}-\\d{4}` by default; Odoo's default numbering is
`INV/\\d{4}/\\d{5}`). Where it came from is `invoice_number_pattern_source`: `default`, `erp`
(the ERP sync read it from the tenant's own invoices, `infer_pattern`) or `admin` (Settings).

**Inferring it** (`infer_pattern`): each number becomes its shape: letters kept (upper case),
each run of digits `\\d{n}`, any other character literal (escaped when the regex needs it).
`INV/2026/00001` → `INV/\\d{4}/\\d{5}`. The most common shape wins only when it covers at
least 80% of the numbers (a mixed ledger gives no answer, and the default stays).

**An admin's format** is checked before it is saved (`pattern_problem`): it must compile, be at
most 100 characters, not fit the empty text, have no lookarounds, named or flag groups (`(?`)
and no backreferences (`\\1`, `\\g<…>`), and its letters must be capitals (numbers are compared
in capitals). Bank and email texts are cut to 1,000 characters before any of these run.

**Variants** (`Shape`, used by cash matching's `find_invoice_refs` and by `normalise_to_tenant`):
for the common `PREFIX sep YEAR sep SERIAL` shape, with `sep` one of `-`, `/` or `.`, people
also write the number with spaces, other separators, no separator or in lower case, and
banks drop the prefix. Each reading is the tenant's own canonical form (its separator):

- `INV-\\d{4}-\\d{4}`: `INV 2026 0073`, `inv/2026/0073`, `INV20260073`, `2026-0073` are all
  `INV-2026-0073`;
- `INV/\\d{4}/\\d{5}`: `INV 2026 00001`, `inv-2026-00001`, `INV.2026.00001`, `INV202600001`,
  `2026/00001` are all `INV/2026/00001`.

**What is never read** (ambiguous): a digit run of another length. With no separator the
year is the first 4 digits and the serial exactly the next `n`, so `INV202600001` (4 + 5) is
`INV/2026/00001`, but `INV2026000001` (4 + 6) is nothing: it could be a mistyped serial or
another document, and guessing would put money on the wrong invoice. A serial with no year
(`INV00001`) is a *short serial*: cash matching resolves it only when exactly one invoice
ends in it.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from cashflow.llm.schemas import ARABIC_DIGITS

DEFAULT_PATTERN = r"INV-\d{4}-\d{4}"
SOURCES = ("default", "erp", "admin")
MAX_PATTERN = 100
FIT_SHARE = 0.8  # the most common shape must cover this share of the numbers
EXAMPLE_YEAR = "2026"  # fixed: the example is part of a recorded prompt's input

# Characters of an invoice number that are literal in a regex outside a class: kept as is,
# so the Odoo shape reads `INV/\d{4}/\d{5}` and the default `INV-\d{4}-\d{4}`.
_PLAIN = frozenset("-/_:,@ ")
# Separators people put between the parts of a number (spaces, hyphens, slashes, dots).
SEP = r"[\s\-_/.]*"
# `PREFIX sep \d{4} sep \d{n}`, the separators the same: `-`, `/` or `.` (as a tenant or
# `infer_pattern` writes them, escaped or not). An optional `^…$` around it.
_SHAPE = re.compile(r"^\^?([A-Z]+)(-|\\-|/|\\/|\\\.)\\d\{4\}\2\\d\{([1-9][0-9]?)\}\$?$")


# ------------------------------------------------------------------ the format itself
def _shape_of(number: str) -> str:
    out: list[str] = []
    for run in re.finditer(r"[0-9]+|[A-Za-z]+|.", number.strip().translate(ARABIC_DIGITS)):
        text = run.group(0)
        if text.isdigit():
            out.append(rf"\d{{{len(text)}}}")
        elif text.isascii() and text.isalpha():
            out.append(text.upper())
        else:
            out.append(text if text in _PLAIN else re.escape(text))
    return "".join(out)


def infer_pattern(numbers: Iterable[str]) -> str | None:
    """The format most of `numbers` share (at least 80% of them), or None: no numbers, no
    clear majority, a shape without digits, or one that fails `pattern_problem`."""
    shapes = Counter(_shape_of(n) for n in numbers if n.strip())
    total = sum(shapes.values())
    if not total:
        return None
    shape, count = shapes.most_common(1)[0]
    if count / total < FIT_SHARE or r"\d" not in shape or pattern_problem(shape) is not None:
        return None
    return shape


def clean_pattern(text: str) -> str:
    """An admin's input as stored: trimmed, without a leading `^` or trailing `$` (the format
    is always matched against one whole number, and searched for as a whole token)."""
    t = text.strip()
    t = t.removeprefix("^")
    if t.endswith("$") and not t.endswith(r"\$"):
        t = t[:-1]
    return t


def pattern_problem(pattern: str) -> str | None:
    """Why this format can't be used (the 422 reason), or None when it can."""
    if not pattern:
        return "the format is empty"
    if len(pattern) > MAX_PATTERN:
        return f"the format is longer than {MAX_PATTERN} characters"
    if "(?" in pattern:
        return "no lookarounds, named or flag groups: the format may not contain (?"
    if re.search(r"\\(?:[1-9]|g<)", pattern):
        return r"no backreferences (\1, \g<name>)"
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        return f"not a valid regular expression: {exc.msg}"
    if compiled.fullmatch(""):
        return "the format fits an empty number: it must need at least one character"
    if re.search(r"[a-z]", re.sub(r"\\.", "", re.sub(r"\[[^\]]*\]", "", pattern))):
        return "write the letters in capitals (INV, not inv): numbers are compared in capitals"
    return None


@lru_cache(maxsize=256)
def compile_invoice_pattern(pattern: str) -> re.Pattern[str]:
    """The format, compiled once. Use `.fullmatch` on one number."""
    return re.compile(pattern)


def fits(number: str, pattern: str) -> bool:
    return compile_invoice_pattern(pattern).fullmatch(number) is not None


def share_fitting(numbers: Iterable[str], pattern: str) -> float:
    """The share of `numbers` that fit the format (1.0 for no numbers: nothing contradicts)."""
    values = list(numbers)
    if not values:
        return 1.0
    return sum(fits(n, pattern) for n in values) / len(values)


def example_number(pattern: str) -> str | None:
    """One invented number in the format, for a prompt: `INV-\\d{4}-\\d{4}` → `INV-2026-0042`.
    None when the format is not made of plain characters and `\\d{n}` only."""
    shape = tenant_shape(pattern)
    if shape is not None:
        return shape.number(EXAMPLE_YEAR, _serial(shape.serial_digits))
    first = True

    def digits(m: re.Match[str]) -> str:
        nonlocal first
        n = int(m.group(1))
        out = EXAMPLE_YEAR if first and n == 4 else _serial(n)
        first = False
        return out

    candidate = re.sub(r"\\d\{([1-9][0-9]?)\}", digits, clean_pattern(pattern))
    candidate = re.sub(r"\\([^\w\s])", r"\1", candidate)  # `\.` → `.`
    if re.search(r"[\\\[\](){}|*+?^$]", candidate) or not fits(candidate, pattern):
        return None
    return candidate


def _serial(n: int) -> str:
    return "42".rjust(n, "0") if n >= 2 else "7"


# ------------------------------------------------------------------ finding numbers in text
def plain(text: str) -> str:
    """Arabic-Indic digits read as ASCII, upper case: how every scan reads a text."""
    return text.translate(ARABIC_DIGITS).upper()


@lru_cache(maxsize=256)
def token_regex(pattern: str) -> re.Pattern[str]:
    """The format as a whole token: not inside a longer run of letters or digits
    (`INV-2026-00421` is not `INV-2026-0042`). Case-insensitive."""
    return re.compile(rf"(?<![A-Z0-9])(?:{pattern})(?![A-Z0-9])", re.IGNORECASE)


def numbers_in(text: str, pattern: str) -> list[str]:
    """Every number of the format written in `text`, upper case, in order, each once.
    Arabic-Indic digits read as ASCII. Exact forms only (see `normalise_to_tenant`)."""
    found = (
        m.group(0).upper() for m in token_regex(pattern).finditer(text.translate(ARABIC_DIGITS))
    )
    return list(dict.fromkeys(found))


def without_numbers(text: str, pattern: str) -> str:
    """`text` with every number of the format blanked out (so its digits are not read as an
    amount). Arabic-Indic digits are read as ASCII first."""
    return token_regex(pattern).sub(" ", text.translate(ARABIC_DIGITS))


# ------------------------------------------------------------------ variants
@dataclass(frozen=True, slots=True)
class Shape:
    """A `PREFIX sep YEAR sep SERIAL` format: `INV/\\d{4}/\\d{5}` = ("INV", "/", 5)."""

    prefix: str
    sep: str
    serial_digits: int

    def number(self, year: str, serial: str) -> str:
        return f"{self.prefix}{self.sep}{year}{self.sep}{serial}"

    @property
    def full(self) -> re.Pattern[str]:
        """The prefix, a 4-digit year and the serial, any separators between them (none, too),
        and more serials after a slash (`INV-2026-0053/0054`): groups year, serial, more."""
        return _full(self.prefix, self.serial_digits)

    @property
    def no_prefix(self) -> re.Pattern[str]:
        """`2026-0042` (the bank dropped the prefix): a 20xx year, one separator, the serial."""
        return _no_prefix(self.sep, self.serial_digits)

    @property
    def short(self) -> re.Pattern[str]:
        """`INV0094`: the prefix and a serial with no year (a short serial)."""
        return _short(self.prefix, self.serial_digits)


@lru_cache(maxsize=256)
def tenant_shape(pattern: str) -> Shape | None:
    """The format's parts when it is a `PREFIX sep \\d{4} sep \\d{n}` one, else None (then only
    exact matches of the format count)."""
    m = _SHAPE.match(pattern)
    if m is None:
        return None
    return Shape(m.group(1), m.group(2).removeprefix("\\"), int(m.group(3)))


@lru_cache(maxsize=64)
def _full(prefix: str, digits: int) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![A-Z0-9]){prefix}{SEP}(\d{{4}}){SEP}(\d{{{digits}}})(?![0-9])"
        rf"((?:\s*/\s*\d{{{digits}}}(?![0-9]))*)"
    )


@lru_cache(maxsize=64)
def _no_prefix(sep: str, digits: int) -> re.Pattern[str]:
    seps = "".join(dict.fromkeys(f"-/{sep}"))
    return re.compile(rf"(?<![A-Z0-9])(20\d\d)[{re.escape(seps)}](\d{{{digits}}})(?![0-9])")


@lru_cache(maxsize=64)
def _short(prefix: str, digits: int) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Z0-9]){prefix}[\s\-_.]*(\d{{{digits}}})(?![0-9])(?!{SEP}\d)")


def normalise_to_tenant(ref: str, pattern: str) -> str | None:
    """One written invoice number as the tenant's canonical number, or None when it is not
    one: exact (any case, Arabic-Indic digits, spaces dropped), or one of the variants of a
    `PREFIX sep YEAR sep SERIAL` format (the list above). The result always fits."""
    text = plain(ref).strip()
    for candidate in (text, re.sub(r"\s+", "", text)):
        if fits(candidate, pattern):
            return candidate
    shape = tenant_shape(pattern)
    if shape is None:
        return None
    m = shape.full.fullmatch(text)
    if m is None or m.group(3):  # one number only: `INV-2026-0053/0054` is two
        m = shape.no_prefix.fullmatch(text)
    if m is None:
        return None
    number = shape.number(m.group(1), m.group(2))
    return number if fits(number, pattern) else None
