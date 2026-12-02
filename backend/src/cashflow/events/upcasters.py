"""Upcasters (phase 5.4, ADR-035): turn an old version's payload into the next version's.

A breaking change to an event (a field renamed or removed, a type changed, a new required
field) is a **new version** `v<N+1>.json` + **one upcaster** `(event_type, N)` here, which turns
a v<N> payload into a v<N+1> one. Consumers only ever handle the current version:
`upcast(type, 1, 3, payload)` runs v1→v2, then v2→v3. Messages written before the change (still
in Kafka for 7 days, in the outbox, in a DLQ waiting for a replay) stay readable that way.

    @upcaster("ar.payment.applied", 1)
    def _payment_applied_v1(p: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in p.items() if k != "value_date"}
        return out | {"paid_on": p["value_date"]}           # v2 renamed value_date → paid_on

Rules (`make schema-check` enforces the first two):
- every version below the current one has a chain of upcasters up to it;
- an upcaster's output for the old schema's examples (and a payload synthesised from the old
  schema) must validate against the new version;
- pure functions of the payload: no I/O, no clock, no randomness (a replay must give the same
  result); keep unknown keys (`_trace`, fields a newer producer added) as they are.

None registered today: every event type is at v1.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

Payload = dict[str, Any]
Upcaster = Callable[[Payload], Payload]

UPCASTERS: dict[tuple[str, int], Upcaster] = {}


class NoUpcaster(LookupError):
    """No way from this version to the next one."""


def upcaster(event_type: str, from_version: int) -> Callable[[Upcaster], Upcaster]:
    """Register `fn` as v`from_version` → v`from_version + 1` for `event_type`."""

    def register(fn: Upcaster) -> Upcaster:
        key = (event_type, from_version)
        if key in UPCASTERS:
            raise ValueError(f"two upcasters for {event_type} v{from_version}")
        UPCASTERS[key] = fn
        return fn

    return register


def upcast(
    event_type: str,
    from_version: int,
    to_version: int,
    payload: Payload,
    registry: dict[tuple[str, int], Upcaster] | None = None,
) -> Payload:
    """`payload` (at `from_version`) → `to_version`, one step at a time. The input is never
    changed in place."""
    steps = UPCASTERS if registry is None else registry
    out = dict(payload)
    for version in range(from_version, to_version):
        step = steps.get((event_type, version))
        if step is None:
            raise NoUpcaster(f"{event_type}: no upcaster from v{version} to v{version + 1}")
        out = step(dict(out))
    return out


def missing(
    event_type: str, current: int, registry: dict[tuple[str, int], Upcaster] | None = None
) -> list[int]:
    """The versions below `current` with no upcaster to their next version."""
    steps = UPCASTERS if registry is None else registry
    return [v for v in range(1, current) if (event_type, v) not in steps]
