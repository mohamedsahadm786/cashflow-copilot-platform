"""Phase 2.6: released prompts are immutable. Recordings are keyed by name@version, not by
the words, so an in-place edit would replay old answers and the eval gate would pass while
production changed (found while proving the gate, 23 Nov 2026)."""

from __future__ import annotations

import json
from pathlib import Path

from cashflow.llm import prompt_lock


def test_no_released_prompt_was_edited_and_every_prompt_is_locked() -> None:
    locked = json.loads(prompt_lock.LOCK_FILE.read_text(encoding="utf-8"))
    assert prompt_lock.problems(locked, prompt_lock.digests()) == []


def test_an_edit_a_deletion_and_a_new_file_are_each_named(tmp_path: Path) -> None:
    for name, text in (("match_ambiguous/v2.md", "old words"), ("bank_reference/v1.md", "x")):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    locked = prompt_lock.digests(tmp_path)
    (tmp_path / "match_ambiguous/v2.md").write_text("old words. Be careful.", encoding="utf-8")
    (tmp_path / "bank_reference/v1.md").unlink()
    (tmp_path / "match_ambiguous/v3.md").write_text("new words", encoding="utf-8")
    assert prompt_lock.problems(locked, prompt_lock.digests(tmp_path)) == [
        "match_ambiguous@v2 was edited after release: put the change in a new version file",
        "bank_reference@v1 is locked but its file is gone",
        "match_ambiguous@v3 is not locked: run `python -m cashflow.llm.prompt_lock`",
    ]


def test_line_endings_dont_count_as_an_edit(tmp_path: Path) -> None:
    lf, crlf = tmp_path / "lf.md", tmp_path / "crlf.md"
    lf.write_bytes(b"<!-- system -->\nYou match payments.\n")
    crlf.write_bytes(b"<!-- system -->\r\nYou match payments.\r\n")
    assert prompt_lock.digest(lf) == prompt_lock.digest(crlf)
