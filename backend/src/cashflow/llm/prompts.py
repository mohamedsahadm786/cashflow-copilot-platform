"""Versioned prompt files (docs/BLUEPRINT.md section 13.2 step 5).

A prompt lives in `llm/prompts/{name}/v{n}.md` and is never edited once a fixture or an
eval baseline depends on it: a change is a new file `v{n+1}.md`, so every recorded answer
and every eval score stays tied to the exact words that produced it.

File format: two parts, each starting with a marker line.

    <!-- system -->
    You match bank payments to invoices. ...      (fixed text: no variables)
    <!-- user -->
    Bank line: $bank_line
    Open invoices: $invoices

Rules, all checked here:
- The system part has **no variables**. It is the same bytes on every call, so the
  provider can cache it (a cache is a prefix match: one changed byte and it misses).
- The user part uses `$name` placeholders (`$$` is a literal dollar sign).
- Every placeholder must get a value and every value must be used: a typo in either
  place is an error, not a silently empty prompt.
- Strings, decimals, UUIDs and dates go in as plain text (`52480.00`); lists, dicts and
  numbers as canonical JSON (sorted keys), so the same input always renders the same
  text and the same fixture key.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from string import Template
from typing import Any

from cashflow.llm.types import PromptError, PromptRef

PROMPTS_DIR = Path(__file__).with_name("prompts")
SYSTEM_MARKER = "<!-- system -->"
USER_MARKER = "<!-- user -->"
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    system: str
    user: str


def _json_default(value: object) -> str:
    if isinstance(value, Decimal | uuid.UUID | dt.date | dt.datetime):
        return str(value)
    raise TypeError(f"{type(value).__name__} can't go into a prompt")


def canonical_json(value: Any) -> str:
    """One text per value: sorted keys, no spaces, non-ASCII kept (Arabic stays readable)."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default
        )
    except (TypeError, ValueError) as exc:
        raise PromptError(f"variables must be JSON-serialisable: {exc}") from exc


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Decimal | uuid.UUID | dt.date):  # one plain value: no JSON quotes
        return str(value)
    return canonical_json(value)


class PromptStore:
    def __init__(self, root: Path = PROMPTS_DIR) -> None:
        self._root = root
        self._cache: dict[PromptRef, tuple[str, Template]] = {}

    def _load(self, ref: PromptRef) -> tuple[str, Template]:
        if ref in self._cache:
            return self._cache[ref]
        if not _NAME.match(ref.name) or ref.version < 1:
            raise PromptError(f"bad prompt reference {ref}")
        path = self._root / ref.name / f"v{ref.version}.md"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise PromptError(f"prompt {ref} not found at {path}") from exc
        if text.count(SYSTEM_MARKER) != 1 or text.count(USER_MARKER) != 1:
            raise PromptError(f"{path}: needs exactly one {SYSTEM_MARKER} and one {USER_MARKER}")
        head, _, rest = text.partition(SYSTEM_MARKER)
        system, _, user = rest.partition(USER_MARKER)
        if head.strip() or not system.strip() or not user.strip():
            raise PromptError(f"{path}: the system part must come first and both must have text")
        system_t = Template(system.strip())
        if not system_t.is_valid() or system_t.get_identifiers():
            raise PromptError(f"{path}: the system part must not use variables (caching)")
        user_t = Template(user.strip())
        if not user_t.is_valid():
            raise PromptError(f"{path}: invalid placeholder in the user part ($$ for a $)")
        # The system part is plain text; `$$` in it still means one `$`.
        loaded = (system_t.substitute({}), user_t)
        self._cache[ref] = loaded
        return loaded

    def render(self, ref: PromptRef, variables: dict[str, Any]) -> RenderedPrompt:
        system, user_t = self._load(ref)
        wanted = set(user_t.get_identifiers())
        given = set(variables)
        if wanted != given:
            missing, unused = sorted(wanted - given), sorted(given - wanted)
            raise PromptError(f"prompt {ref}: missing variables {missing}, unused {unused}")
        user = user_t.substitute({k: _as_text(v) for k, v in variables.items()})
        return RenderedPrompt(system=system, user=user)
