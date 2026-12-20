"""Passwords, the permission matrix and how a client's IP is counted."""

from __future__ import annotations

import pytest
from argon2 import PasswordHasher

from cashflow.auth.login_limits import account_key, client_key
from cashflow.auth.passwords import (
    MIN_LENGTH,
    WeakPasswordError,
    hash_password,
    needs_rehash,
    verify_password,
)
from cashflow.auth.permissions import ROLE_PERMISSIONS, Permission, has_permission
from cashflow.db.enums import Role

GOOD = "correct horse battery staple"


# ------------------------------------------------------------------ passwords
def test_argon2id_round_trip() -> None:
    stored = hash_password(GOOD)
    assert stored.startswith("$argon2id$")
    assert GOOD not in stored
    assert verify_password(stored, GOOD)
    assert not verify_password(stored, GOOD + "!")


def test_same_password_gives_different_hashes() -> None:
    assert hash_password(GOOD) != hash_password(GOOD)  # a fresh random salt each time


def test_no_user_is_just_false() -> None:
    assert verify_password(None, GOOD) is False


def test_broken_stored_hash_is_false_not_a_crash() -> None:
    assert verify_password("not-a-hash", GOOD) is False


@pytest.mark.parametrize(
    ("password", "ok"),
    [("x" * (MIN_LENGTH - 1), False), ("x" * MIN_LENGTH, True), ("x" * 129, False)],
)
def test_length_policy(password: str, ok: bool) -> None:
    if ok:
        hash_password(password)
    else:
        with pytest.raises(WeakPasswordError):
            hash_password(password)


def test_weaker_old_hashes_are_flagged_for_rehash() -> None:
    old = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(GOOD)
    assert needs_rehash(old)
    assert verify_password(old, GOOD)  # still accepted, then upgraded at login
    assert not needs_rehash(hash_password(GOOD))


# ------------------------------------------------------------------ the matrix (BLUEPRINT 12.4)
P = Permission
EXPECTED = {
    # read, approve, upload, limits, manage, audit, release hold (4.0), documents (P2-11)
    Role.VIEWER: (1, 0, 0, 0, 0, 0, 0, 0),
    Role.ANALYST: (1, 1, 1, 0, 0, 0, 0, 0),
    Role.CONTROLLER: (1, 1, 1, 1, 0, 1, 1, 1),
    Role.TENANT_ADMIN: (1, 1, 0, 1, 1, 1, 1, 1),
}
COLUMNS = (
    P.READ_DATA,
    P.APPROVE,
    P.UPLOAD_AND_MATCH,
    P.READ_LIMITS,
    P.MANAGE_TENANT,
    P.READ_AUDIT,
    P.RELEASE_SALES_HOLD,
    P.MANAGE_DOCUMENTS,
)


def test_every_role_and_permission_is_in_the_matrix() -> None:
    assert set(ROLE_PERMISSIONS) == set(Role)
    assert set(COLUMNS) == set(Permission)


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("permission", COLUMNS)
def test_matrix(role: Role, permission: Permission) -> None:
    expected = bool(EXPECTED[role][COLUMNS.index(permission)])
    assert has_permission(role, permission) is expected


# ------------------------------------------------------------------ counting clients
@pytest.mark.parametrize(
    ("ip", "counted_as"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),  # IPv4 written as IPv6
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),  # same /64, same counter
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        (None, "unknown"),
        ("testclient", "testclient"),
    ],
)
def test_client_key(ip: str | None, counted_as: str) -> None:
    assert client_key(ip) == counted_as


def test_account_key_hides_the_email_and_ignores_case() -> None:
    key = account_key("rimalcrest", "Priya@Rimalcrest.ae")
    assert "priya" not in key.lower() and len(key) == 64
    assert key == account_key("RIMALCREST", "priya@rimalcrest.ae")
    assert key != account_key("othertenant", "priya@rimalcrest.ae")
