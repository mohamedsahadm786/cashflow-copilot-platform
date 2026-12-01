"""The AR dashboard (phase 4.6; BLUEPRINT 11.2).

GET /api/v1/dashboard?as_of=YYYY-MM-DD   every tenant role (READ_DATA); one tenant
                                         transaction, 8 aggregate SQL statements

`as_of` defaults to today in the UAE (`app.state.today` when a test sets one, else
`uae_today()`); a later date than today is refused (422 `bad-as-of`: a dashboard of the
future would be a guess). Queue ages are counted to now (`app.state.now` when a test sets
one). The definitions of every number are in `cashflow.metrics.dashboard` and travel in the
answer, block by block.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from cashflow.api.collections import Today
from cashflow.api.deps import Principal, TenantSession, require
from cashflow.api.problems import ProblemError
from cashflow.auth.permissions import Permission
from cashflow.metrics.dashboard import DashboardOut, build_dashboard

router = APIRouter(prefix="/api/v1", tags=["dashboard"])
Reader = Annotated[Principal, Depends(require(Permission.READ_DATA))]
EARLIEST = dt.date(2000, 1, 1)


def api_now(request: Request) -> dt.datetime:
    clock = getattr(request.app.state, "now", None)
    return clock() if callable(clock) else dt.datetime.now(dt.UTC)


Now = Annotated[dt.datetime, Depends(api_now)]


@router.get("/dashboard", response_model=DashboardOut)
async def dashboard(
    principal: Reader,
    session: TenantSession,
    today: Today,
    now: Now,
    as_of: Annotated[dt.date | None, Query()] = None,
) -> DashboardOut:
    day = today if as_of is None else as_of
    if not EARLIEST <= day <= today:
        raise ProblemError(
            "bad-as-of",
            "Bad as-of date",
            422,
            detail=f"as_of must be between {EARLIEST.isoformat()} and today ({today.isoformat()}).",
        )
    return await build_dashboard(session, day, now)
