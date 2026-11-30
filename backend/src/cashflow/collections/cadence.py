"""The dunning cadence and the case's next move, as pure functions (phase 4.1; values approved
by the user 30 Nov 2026).

| Step | Name          | Day (after the due date) | Tone     | Approved by          |
|------|---------------|--------------------------|----------|----------------------|
| 0    | pre-due       | -3 (setting, default off) | friendly | analyst or above  |
| 1    | friendly      | +1                       | friendly | analyst or above     |
| 2    | firm          | +15                      | firm     | analyst or above     |
| 3    | final notice  | +30                      | final    | **controller** or up |
| 4    | call     | +45      | no email: a controller task "call the customer" |

The days are tenant settings (`tenants.dunning_*`): each 1-120, strictly increasing. Dates
are UAE dates (`Asia/Dubai`), and "today" is always passed in (`cashflow.crm.holds.uae_today`
in production, a fixed date in tests): never the machine's clock, never a date from outside.

**A case that starts late** (the scan found an invoice already 20 days overdue) goes to the
**highest step whose day has been reached**, never through the earlier ones in a burst: one
reminder, the one that fits the invoice's age.

**No burst after a pause** either: the next reminder is never earlier than **7 days after
the last one sent** (`MIN_GAP_DAYS`), whatever the step dates say. A case resumed after a
dispute continues from the step it was at.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import IntEnum
from itertools import pairwise

MIN_GAP_DAYS = 7  # at most one reminder per case per 7 days
PRE_DUE_DAYS = 3  # the pre-due reminder: 3 days before the due date
PROMISE_GRACE_DAYS = 3  # a promise to pay pauses until the promised date + 3 days
UNVERIFIED_PROMISE_DAYS = 7  # a promise whose date isn't in the email: pause 7 days
DAY_MIN, DAY_MAX = 1, 120


class Step(IntEnum):
    PRE_DUE = 0
    FRIENDLY = 1
    FIRM = 2
    FINAL_NOTICE = 3
    CALL = 4  # not an email: automation stops, a controller calls the customer


STEP_NAMES = {
    Step.PRE_DUE: "pre_due",
    Step.FRIENDLY: "friendly",
    Step.FIRM: "firm",
    Step.FINAL_NOTICE: "final_notice",
    Step.CALL: "call",
}
TONES = {
    Step.PRE_DUE: "friendly",
    Step.FRIENDLY: "friendly",
    Step.FIRM: "firm",
    Step.FINAL_NOTICE: "final",
}


@dataclass(frozen=True, slots=True)
class Cadence:
    friendly_day: int = 1
    firm_day: int = 15
    final_day: int = 30
    stop_day: int = 45
    pre_due: bool = False

    def problems(self) -> list[str]:
        """Why these settings are refused (empty = valid). The settings API and a database
        CHECK hold the same rule."""
        days = {
            "friendly_day": self.friendly_day,
            "firm_day": self.firm_day,
            "final_day": self.final_day,
            "stop_day": self.stop_day,
        }
        out = [
            f"{name} must be a whole number from {DAY_MIN} to {DAY_MAX}"
            for name, value in days.items()
            if not DAY_MIN <= value <= DAY_MAX
        ]
        values = list(days.values())
        if any(a >= b for a, b in pairwise(values)):
            out.append("the days must be strictly increasing: friendly < firm < final < stop")
        return out

    def offset(self, step: Step) -> int:
        """The step's day relative to the due date (pre-due is negative)."""
        return {
            Step.PRE_DUE: -PRE_DUE_DAYS,
            Step.FRIENDLY: self.friendly_day,
            Step.FIRM: self.firm_day,
            Step.FINAL_NOTICE: self.final_day,
            Step.CALL: self.stop_day,
        }[step]

    def steps(self) -> list[Step]:
        """The steps this tenant uses, in order."""
        first = [Step.PRE_DUE] if self.pre_due else []
        return [*first, Step.FRIENDLY, Step.FIRM, Step.FINAL_NOTICE, Step.CALL]

    def date_of(self, step: Step, due_date: dt.date) -> dt.date:
        return due_date + dt.timedelta(days=self.offset(step))

    def start_on(self, due_date: dt.date) -> dt.date:
        """The first day a case for this invoice has anything to do."""
        return self.date_of(self.steps()[0], due_date)


def days_overdue(due_date: dt.date, today: dt.date) -> int:
    """Days past the due date (negative before it)."""
    return (today - due_date).days


@dataclass(frozen=True, slots=True)
class NextStep:
    """What the case does next: `step` is due `on`. `on <= today` means now."""

    step: Step
    on: dt.date


def next_step(
    cadence: Cadence,
    due_date: dt.date,
    today: dt.date,
    last_handled: int | None,
    last_sent_on: dt.date | None,
) -> NextStep | None:
    """The next step after `last_handled` (None = nothing handled yet), and its date.

    - Not started: the highest step whose date has come (a late start), else the first step.
    - Started: the step after the last handled one; a late case skips to the highest
      reached step too (a skipped reminder is never sent afterwards).
    - Never sooner than `MIN_GAP_DAYS` after the last reminder sent (no burst after a
      pause or a late start). The call step is not an email, so the gap doesn't apply.
    - None: every step handled (the call was the last)."""
    remaining = [s for s in cadence.steps() if last_handled is None or s > last_handled]
    if not remaining:
        return None
    reached = [s for s in remaining if cadence.date_of(s, due_date) <= today]
    step = reached[-1] if reached else remaining[0]
    on = cadence.date_of(step, due_date)
    if step is not Step.CALL and last_sent_on is not None:
        on = max(on, last_sent_on + dt.timedelta(days=MIN_GAP_DAYS))
    return NextStep(step, on)
