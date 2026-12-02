"""A time limit on every integration test (pytest-timeout).

A test that waits forever (a stalled download, a workflow that never ends, a lock) used to
print nothing until CI's 15-minute job limit cancelled the whole job, with no traceback
(2 Dec 2026, run 46937912661: the Temporal test-server download had no timeout). With a limit
the test fails on its own, with the stack of where it was stuck, and the suite goes on.

120 s: the slowest integration test takes 31.5 s in a full local run (the 110-email mailbox
sync; every other test is under 12 s) and the whole suite ~4 minutes in CI, so 120 s is ~4x
the slowest and still leaves room for a few hangs inside the job's 15 minutes. The `odoo` and
`salesforce` tests talk to a real Odoo or Salesforce org, run only by hand and are not timed
here: they keep no limit. A test that legitimately needs longer says so with its own
`@pytest.mark.timeout(N)`.
"""

from __future__ import annotations

import pytest

INTEGRATION_TEST_TIMEOUT_S = 120
UNTIMED_MARKERS = ("odoo", "salesforce")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.get_closest_marker("timeout") is not None:
            continue
        if any(item.get_closest_marker(m) is not None for m in UNTIMED_MARKERS):
            continue
        if item.get_closest_marker("integration") is not None:
            item.add_marker(pytest.mark.timeout(INTEGRATION_TEST_TIMEOUT_S))
