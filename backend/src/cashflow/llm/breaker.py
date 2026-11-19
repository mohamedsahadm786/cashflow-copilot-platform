"""Circuit breaker, one per provider (docs/BLUEPRINT.md section 13.3).

    closed     calls go through; outcomes are counted
    open       calls are skipped at once (the gateway falls back within the tier)
    half-open  after `open_s`, ONE real call is let through as the trial:
               success → closed, failure → open for another `open_s`

It opens on either rule (values in models.toml `[breaker]`):
- `consecutive_failures` failures in a row (low traffic: the rule that usually fires);
- a failure rate >= `failure_rate` over the last `window_s`, once at least `min_calls`
  calls fall in the window (catches "every second call fails").

A failure is a provider that didn't answer: timeout, connection error, 429, 5xx (the gateway
passes only `ProviderError(retryable=True)` here). A 400, a refusal or a cut-off answer means
the provider is up, so it counts as a success for health. One counted failure is one call
that still failed after the SDK's own retries.

State lives in this process's memory: each API pod and worker learns on its own (the same
choice resilience4j and Polly make). asyncio runs one coroutine at a time, so no lock is
needed; this class is not thread-safe.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True, slots=True)
class BreakerSettings:
    consecutive_failures: int = 5
    failure_rate: float = 0.5
    window_s: float = 30.0
    min_calls: int = 10
    open_s: float = 60.0


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        settings: BreakerSettings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self._settings = settings
        self._clock = clock
        self._state = BreakerState.CLOSED
        self._in_a_row = 0
        self._window: deque[tuple[float, bool]] = deque()  # (when, failed)
        self._opened_at = 0.0
        self._trial_in_flight = False

    @property
    def state(self) -> BreakerState:
        return self._state

    def allow(self) -> bool:
        """May a call go to this provider now? In half-open, only one trial at a time."""
        if self._state is BreakerState.CLOSED:
            return True
        if self._state is BreakerState.OPEN:
            if self._clock() - self._opened_at < self._settings.open_s:
                return False
            self._state = BreakerState.HALF_OPEN
        if self._trial_in_flight:
            return False
        self._trial_in_flight = True
        return True

    def record_success(self) -> None:
        if self._state is BreakerState.HALF_OPEN:
            self._close()
            return
        self._in_a_row = 0
        self._add(failed=False)

    def record_failure(self) -> None:
        if self._state is BreakerState.HALF_OPEN:
            self._open()
            return
        self._in_a_row += 1
        self._add(failed=True)
        failures = sum(failed for _, failed in self._window)
        calls = len(self._window)
        if self._in_a_row >= self._settings.consecutive_failures or (
            calls >= self._settings.min_calls and failures / calls >= self._settings.failure_rate
        ):
            self._open()

    def release(self) -> None:
        """The call ended with no verdict (cancelled): free the trial slot, change nothing."""
        self._trial_in_flight = False

    def _add(self, *, failed: bool) -> None:
        now = self._clock()
        self._window.append((now, failed))
        while self._window and now - self._window[0][0] > self._settings.window_s:
            self._window.popleft()

    def _open(self) -> None:
        self._state = BreakerState.OPEN
        self._opened_at = self._clock()
        self._trial_in_flight = False

    def _close(self) -> None:
        self._state = BreakerState.CLOSED
        self._in_a_row = 0
        self._window.clear()
        self._trial_in_flight = False
