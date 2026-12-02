"""Demo 4 finding 1: the sign-in's return path is only ever one of our own pages (no open
redirect, CWE-601). The frontend has the same table (`frontend/src/test/returnPath.test.ts`)."""

from __future__ import annotations

import pytest

from cashflow.auth.return_path import MAX_LENGTH, safe_return_path


@pytest.mark.parametrize(
    "path",
    [
        "/oauth/consent?request=sealed-abc_DEF-123",
        "/dashboard",
        "/dashboard?as_of=2026-11-15",
        "/collections/1f0e5a8e-0000-4000-8000-000000000001",
        "/disputes/9b1c",
        "/settings/bank-accounts",
        "/invoices?status=open",
    ],
)
def test_our_own_pages_pass(path: str) -> None:
    assert safe_return_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        "dashboard",  # not rooted
        "https://evil.example/oauth/consent",
        "http://localhost:5173/dashboard",  # even our own origin: absolute is refused
        "javascript:alert(1)",
        "//evil.example/dashboard",
        "///evil.example",
        "/\\evil.example",
        "\\\\evil.example",
        "/dashboard\\..\\..\\evil",
        "/%2F%2Fevil.example",
        "/%2f%2fevil.example",
        "/%5Cevil.example",
        "/dashboard%2F..%2F..%2Flogin",
        "/%252F%252Fevil.example",  # double encoded
        "/dashboard/../login",
        "/oauth/consent/./../../api/v1/auth/logout",
        "/\tevil.example",
        "/dash board",
        "/dashboard\r\nSet-Cookie: x=1",
        "/%0d%0aLocation: https://evil.example",
        "/login?next=/dashboard",  # not a page we return to
        "/api/v1/auth/logout",
        "/oauth/consentX",  # a prefix that only looks right
        "/dashboard" + "a" * MAX_LENGTH,
    ],
)
def test_anything_else_is_dropped(path: str | None) -> None:
    assert safe_return_path(path) is None
