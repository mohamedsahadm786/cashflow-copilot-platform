"""Customer-controlled text handed to a machine reader as **data** (4.4, the MCP tools).

A customer's name, an alias, a CRM deal name or an ASP's rejection reason was typed by
someone outside the tenant. When an AI assistant reads it through our MCP server, it must
stay a value in a field, never become something that reads differently from what it is:

- the invisible characters that reorder or hide text (bidi overrides and isolates,
  zero-width marks, the BOM) are shown as visible markers `[U+202E]`: the same set and the
  same marker as the 3.9 "Original email (untrusted)" view (`frontend/src/pages/
  OriginalEmail.tsx` `showHidden`), so a "Trojan Source" name can't pass as another;
- other control characters (C0, C1, line and paragraph separators) become a space, and runs
  of whitespace one space: a value is one line, so it can't fake a new paragraph;
- the result is capped (`max_chars`, an ellipsis marks the cut).

It never removes words: deciding what text "means" is not this helper's job (ADR-008: the
assistant gets facts as fields, and the tool descriptions say values are data).
"""

from __future__ import annotations

import re
import unicodedata

# The 3.9 set: U+200B-U+200F, U+202A-U+202E, U+2066-U+2069, U+FEFF.
HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_SPACE = re.compile(r"\s+")
ELLIPSIS = "…"


def _marker(match: re.Match[str]) -> str:
    return f"[U+{ord(match.group(0)):04X}]"


def _visible(ch: str) -> str:
    # Cc = C0/C1 controls (tab and newline too); Zl/Zp = line and paragraph separators.
    return " " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch


def data_text(value: str | None, max_chars: int) -> str | None:
    """`value` as one safe line of at most `max_chars` characters (None stays None)."""
    if value is None:
        return None
    if max_chars < 2:
        raise ValueError("max_chars must be at least 2")
    shown = HIDDEN.sub(_marker, value)
    shown = "".join(_visible(ch) for ch in shown)
    shown = _SPACE.sub(" ", shown).strip()
    if len(shown) > max_chars:
        shown = shown[: max_chars - 1].rstrip() + ELLIPSIS
    return shown
