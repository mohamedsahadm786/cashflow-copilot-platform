"""Liveness and readiness (docs/BLUEPRINT.md section 11.2).

- `/healthz` (liveness): "is this process alive?" It checks **nothing outside the process**.
  If it checked Postgres, a short database blip would make Kubernetes restart every API pod
  at once, turning a small outage into a big one.
- `/readyz` (readiness): "can this process serve traffic right now?" It checks the
  dependencies the API really uses. A failing pod is only taken out of the load balancer,
  not restarted. Temporal and Kafka join the list in the phases where the API starts using
  them (2.3 and 7.x).

Each check has a short timeout, so a hung dependency gives a fast 503 instead of a hung probe.
The response names the failing check but never includes the error text (hosts, users);
that goes to the log.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from cashflow.api.problems import problem_response

log = logging.getLogger(__name__)

ReadinessCheck = Callable[[], Awaitable[Any]]
CHECK_TIMEOUT_SECONDS = 2.0

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


async def _run(name: str, check: ReadinessCheck) -> bool:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            await check()
    except Exception as exc:
        log.warning(
            "readiness check failed",
            extra={"check": name, "error_type": type(exc).__name__, "error": str(exc)},
        )
        return False
    return True


async def run_checks(checks: Mapping[str, ReadinessCheck]) -> dict[str, str]:
    results = await asyncio.gather(*(_run(name, check) for name, check in checks.items()))
    return {name: "ok" if ok else "fail" for name, ok in zip(checks, results, strict=True)}


@router.get("/readyz", response_model=None)
async def readyz(request: Request) -> Response:
    checks: Mapping[str, ReadinessCheck] = request.app.state.readiness_checks
    results = await run_checks(checks)
    if all(v == "ok" for v in results.values()):
        return JSONResponse({"status": "ready", "checks": results})
    return problem_response(
        503,
        title="Not ready",
        detail="A dependency is unavailable",
        checks=results,
        headers={"Retry-After": "5"},
    )
