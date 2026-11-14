"""Rate-limit rules from settings, and the headers a client sees (no Redis needed)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cashflow.ratelimit import Decision, Rule, Rules
from tests.conftest import make_settings


def test_defaults_match_the_blueprint() -> None:
    r = Rules.from_settings(make_settings())
    got = {
        name: (rule.capacity, rule.period_seconds)
        for name, rule in (
            ("user", r.user),
            ("tenant", r.tenant),
            ("upload", r.upload),
            ("export", r.export),
            ("anonymous", r.anonymous),
            ("refresh", r.refresh),
        )
    }
    assert got == {
        "user": (300, 60),
        "tenant": (3000, 60),
        "upload": (30, 3600),
        "export": (10, 60),
        "anonymous": (60, 60),
        "refresh": (10, 60),
    }
    assert r.user.refill_per_second == 5


@pytest.mark.parametrize("value", [0, -1])
def test_a_limit_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(rate_limit_user_per_minute=value)


def test_headers() -> None:
    d = Decision(allowed=True, limit=300, remaining=12, retry_after=0, reset=58)
    assert d.headers() == {
        "RateLimit-Limit": "300",
        "RateLimit-Remaining": "12",
        "RateLimit-Reset": "58",
    }


def test_rule_names_build_the_redis_keys() -> None:
    # deps.rate_limit uses the second word of the name as the key part (t:{t}:rl:upload).
    assert Rule("A3 upload", 30, 3600).name.split()[1] == "upload"
