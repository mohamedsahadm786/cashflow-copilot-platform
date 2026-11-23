"""Released prompts are immutable (phase 2.6; the rule in `prompts.py`, now enforced).

A recording is keyed by the prompt's **name and version**, not its words. So if
`match_ambiguous/v2.md` were edited in place, every replay would still return the answers
recorded for the old words: the eval gate would pass while production behaved differently.
`prompts/LOCK.json` holds the SHA-256 of every released prompt file; a unit test fails when a
locked file changes. A change is a new version (`v3.md`), recorded and gated like any other.

    cd backend && uv run python -m cashflow.llm.prompt_lock     # lock new prompt files
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from cashflow.llm.prompts import PROMPTS_DIR

LOCK_FILE = PROMPTS_DIR / "LOCK.json"


def digest(path: Path) -> str:
    """SHA-256 of the file's text with LF line endings (a Windows checkout may have CRLF)."""
    text = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(text).hexdigest()


def digests(root: Path = PROMPTS_DIR) -> dict[str, str]:
    """`{"match_ambiguous@v2": "9c1e…"}` for every prompt file under `root`."""
    return {
        f"{path.parent.name}@{path.stem}": digest(path) for path in sorted(root.glob("*/v*.md"))
    }


def problems(locked: dict[str, str], current: dict[str, str]) -> list[str]:
    out = [
        f"{ref} was edited after release: put the change in a new version file"
        for ref, value in locked.items()
        if ref in current and current[ref] != value
    ]
    out += [f"{ref} is locked but its file is gone" for ref in locked if ref not in current]
    out += [
        f"{ref} is not locked: run `python -m cashflow.llm.prompt_lock`"
        for ref in current
        if ref not in locked
    ]
    return out


def main() -> int:
    """Add new prompt files to the lock; never change an entry (that is an edit)."""
    locked: dict[str, str] = (
        json.loads(LOCK_FILE.read_text(encoding="utf-8")) if LOCK_FILE.exists() else {}
    )
    current = digests()
    edited = [p for p in problems(locked, current) if "not locked" not in p]
    if edited:
        print("\n".join(edited))
        return 1
    added = sorted(set(current) - set(locked))
    LOCK_FILE.write_text(
        json.dumps(locked | current, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"locked: {', '.join(added) or 'nothing new'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
