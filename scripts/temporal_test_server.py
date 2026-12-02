"""Download the Temporal test server once, bounded and retried (`make temporal-test-server`).

`WorkflowEnvironment.start_time_skipping()` downloads the test-server binary the first time it
runs on a machine (from temporal.download into the temp directory) and then starts it from
there. The SDK's download has **no timeout**: sdk-core builds a plain `reqwest::Client::new()`
(no connect, read or total timeout) for the lookup and the archive
(`temporalio/bridge/sdk-core/crates/sdk-core/src/ephemeral_server/mod.rs`). On a fresh CI
runner that download happened inside the first integration test that uses Temporal
(`test_credit_note_saga.py`). On 2 Dec 2026 it stalled once (run 46937912661) and the job sat
silent until its 15-minute limit; the run before it, on the same commit, passed in 4 minutes.

Here the download runs in a child process that is killed after `DOWNLOAD_TIMEOUT_S` and tried
again (`ATTEMPTS` in all). A killed download leaves `<binary>.downloading` behind, and the next
SDK call would wait 60 s for it to go stale, so it is removed first. Once the binary is in the
temp directory, the tests start it from there and never touch the network.

    uv run --project backend python scripts/temporal_test_server.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

ATTEMPTS = 3
# A compressed archive of a ~60 MB binary from a CDN: seconds on a CI runner (11 s for the
# whole saga test file, download included, in the run that passed). 120 s is generous and
# still bounds the step at ~6 minutes when every attempt stalls.
DOWNLOAD_TIMEOUT_S = 120
RETRY_AFTER_S = 5

WARM_UP = """
import asyncio
from temporalio.testing import WorkflowEnvironment

async def main() -> None:
    env = await WorkflowEnvironment.start_time_skipping()
    await env.shutdown()

asyncio.run(main())
"""


def _binary_prefix() -> str:
    # sdk-core names it `temporal-test-server-<sdk name>-<sdk version>[.exe]` in the temp dir.
    return f"temporal-test-server-sdk-python-{version('temporalio')}"


def _remove_partial_downloads() -> None:
    for path in Path(tempfile.gettempdir()).glob(f"{_binary_prefix()}*.downloading"):
        path.unlink(missing_ok=True)


def main() -> int:
    for attempt in range(1, ATTEMPTS + 1):
        if attempt > 1:
            time.sleep(RETRY_AFTER_S)
        _remove_partial_downloads()
        started = time.monotonic()
        try:
            done = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script
                [sys.executable, "-c", WARM_UP], timeout=DOWNLOAD_TIMEOUT_S, check=False
            )
        except subprocess.TimeoutExpired:
            print(
                f"attempt {attempt}/{ATTEMPTS}: no test server after {DOWNLOAD_TIMEOUT_S} s"
                " (download stalled); killed",
                flush=True,
            )
            continue
        took = time.monotonic() - started
        if done.returncode == 0:
            print(f"Temporal test server ready in {took:.1f} s (attempt {attempt})", flush=True)
            return 0
        print(f"attempt {attempt}/{ATTEMPTS}: failed (exit {done.returncode})", flush=True)
    _remove_partial_downloads()
    print("the Temporal test server could not be downloaded", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
