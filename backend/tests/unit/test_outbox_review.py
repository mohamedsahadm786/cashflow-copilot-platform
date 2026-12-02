"""The 5.1 outbox review stays true (docs/events/OUTBOX_REVIEW.md, ADR-006).

- Every event type the code writes is a row of the review (a new event without a review row
  fails here, so the review can't silently go stale).
- Every `add_event` call hands over the caller's session: the writer has no session of its
  own and never commits, so the event can only commit with the change it describes.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from cashflow.events import outbox

SRC = Path(__file__).resolve().parents[2] / "src" / "cashflow"
REVIEW = Path(__file__).resolve().parents[3] / "docs" / "events" / "OUTBOX_REVIEW.md"


def _calls() -> list[tuple[str, ast.Call]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
                if name == "add_event":
                    found.append((str(path.relative_to(SRC)), node))
    return found


def _event_type(call: ast.Call) -> str:
    """A literal type, or `prefix.*` for an f-string such as f"collection.{event}"."""
    [kw] = [k for k in call.keywords if k.arg == "event_type"]
    v = kw.value
    if isinstance(v, ast.Constant) and isinstance(v.value, str):
        return v.value
    assert isinstance(v, ast.JoinedStr), ast.dump(v)
    head = v.values[0]
    assert isinstance(head, ast.Constant) and isinstance(head.value, str), "start with a literal"
    return f"{head.value}*"


def test_the_code_writes_events_in_many_places() -> None:
    # A floor, not an exact count: the review grows with the code.
    assert len(_calls()) >= 20


def test_every_event_type_in_the_code_has_a_review_row() -> None:
    review = REVIEW.read_text(encoding="utf-8")
    types = {(where, _event_type(c)) for where, c in _calls()}
    missing = sorted(f"{where}: {t}" for where, t in types if f"`{t}`" not in review)
    assert missing == [], f"add a row to {REVIEW.name} for: {missing}"


def test_every_call_passes_the_callers_session() -> None:
    for where, call in _calls():
        assert call.args, f"{where}: add_event(session, ...) takes the session first"
        assert isinstance(call.args[0], ast.Name), f"{where}: pass the transaction's session"


def test_the_writer_never_commits_on_its_own() -> None:
    source = inspect.getsource(outbox.add_event)
    for word in ("commit(", "begin(", "sessionmaker", "tenant_transaction"):
        assert word not in source, word
