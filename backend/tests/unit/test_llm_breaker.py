"""The circuit breaker alone, on a fake clock (values from models.toml `[breaker]`)."""

from __future__ import annotations

from dataclasses import dataclass

from cashflow.llm.breaker import BreakerSettings, BreakerState, CircuitBreaker
from cashflow.llm.catalog import load_catalog

AGREED = BreakerSettings(
    consecutive_failures=5, failure_rate=0.5, window_s=30, min_calls=10, open_s=60
)


@dataclass
class FakeClock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now


def make() -> tuple[CircuitBreaker, FakeClock]:
    clock = FakeClock()
    return CircuitBreaker("anthropic", AGREED, clock), clock


def state(breaker: CircuitBreaker) -> BreakerState:
    return breaker.state  # a call, so mypy doesn't keep an earlier narrowing


def run(breaker: CircuitBreaker, outcomes: str) -> None:
    """'F' = failure, 'S' = success."""
    for outcome in outcomes:
        assert breaker.allow()
        if outcome == "F":
            breaker.record_failure()
        else:
            breaker.record_success()


def test_the_shipped_values_are_the_agreed_ones() -> None:
    assert load_catalog().breaker == AGREED


def test_five_failures_in_a_row_open_it_four_do_not() -> None:
    breaker, _ = make()
    run(breaker, "FFFF")
    assert state(breaker) is BreakerState.CLOSED
    run(breaker, "F")
    assert state(breaker) is BreakerState.OPEN and not breaker.allow()


def test_a_success_resets_the_run() -> None:
    breaker, _ = make()
    run(breaker, "FFFFSFFFF")  # 8 failures, never 5 in a row, only 9 calls in the window
    assert state(breaker) is BreakerState.CLOSED


def test_half_the_calls_failing_opens_it_once_ten_calls_are_in_the_window() -> None:
    breaker, _ = make()
    run(breaker, "SFSFSFSFS")  # 4 of 9 failed: below the 10-call minimum anyway
    assert state(breaker) is BreakerState.CLOSED
    run(breaker, "F")  # 5 of 10 = 50%
    assert state(breaker) is BreakerState.OPEN


def test_outcomes_older_than_the_window_no_longer_count() -> None:
    breaker, clock = make()
    run(breaker, "SSSSFFFFS")  # t = 0: 4 failures of 9
    clock.now += 31
    run(breaker, "FSFSFSFSF")  # t = 31: 5 of 9 in the window; 9 of 18 if old ones counted
    assert state(breaker) is BreakerState.CLOSED


def test_open_skips_for_60_s_then_lets_exactly_one_trial_through() -> None:
    breaker, clock = make()
    run(breaker, "FFFFF")
    clock.now += 59.9
    assert not breaker.allow()
    clock.now += 0.1
    assert breaker.allow()  # the trial
    assert state(breaker) is BreakerState.HALF_OPEN
    assert not breaker.allow()  # a second caller while the trial runs: skipped


def test_a_good_trial_closes_it_and_starts_counting_afresh() -> None:
    breaker, clock = make()
    run(breaker, "FFFFF")
    clock.now += 60
    assert breaker.allow()
    breaker.record_success()
    assert state(breaker) is BreakerState.CLOSED
    run(breaker, "FFFF")  # the old failures are gone: 4 in a row is still closed
    assert state(breaker) is BreakerState.CLOSED


def test_a_failed_trial_opens_it_for_another_60_s() -> None:
    breaker, clock = make()
    run(breaker, "FFFFF")
    clock.now += 60
    assert breaker.allow()
    breaker.record_failure()
    assert state(breaker) is BreakerState.OPEN
    clock.now += 59
    assert not breaker.allow()
    clock.now += 1
    assert breaker.allow()


def test_a_trial_with_no_verdict_frees_the_slot() -> None:
    breaker, clock = make()
    run(breaker, "FFFFF")
    clock.now += 60
    assert breaker.allow()
    breaker.release()  # e.g. the budget refused the call before it reached the provider
    assert state(breaker) is BreakerState.HALF_OPEN and breaker.allow()
