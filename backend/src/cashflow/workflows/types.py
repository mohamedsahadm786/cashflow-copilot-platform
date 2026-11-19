"""What workflows and activities pass to each other (all of it lands in Temporal's history).

Plain frozen dataclasses of strings and ints: Temporal stores them as JSON, and the workflow
sandbox can import this module without touching the database or the network. Ids travel as
strings; the activity turns them back into `uuid.UUID` before it opens a tenant transaction.
Never put file bytes, bank reference text or anything secret here: ids and S3 keys only.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class StatementRef:
    tenant_id: str
    statement_id: str


@dataclass(frozen=True)
class MatchSummary:
    """A statement's credit lines after the rules ran, read back from the database (so a
    retried activity reports the same thing as the first try)."""

    auto_applied: int
    review: int
    unmatched: int
    follow_up: list[str] = field(default_factory=list)  # line ids that need a person


@dataclass(frozen=True)
class LineRef:
    tenant_id: str
    bank_line_id: str


@dataclass(frozen=True)
class LineState:
    status: str
    final: bool  # applied, auto_applied or ignored: nothing left to wait for


@dataclass(frozen=True)
class LineChanged:
    """The `line_changed` signal: "something happened to this line, look again". It only
    wakes the workflow; the database says what actually happened. `event_id` (the outbox
    event that caused it) lets the workflow ignore the same signal sent twice."""

    event_id: str


@dataclass(frozen=True)
class Reminder:
    line: LineRef
    number: int  # 1 = the first reminder (after 3 days), 2 = a day later, ...
