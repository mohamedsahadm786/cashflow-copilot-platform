"""The audit hash: one exact text per value, and every field is covered by the hash."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid

import pytest

from cashflow.audit.log import GENESIS, canonical_json, chain_hash, row_hash
from cashflow.db.enums import ActorType
from cashflow.db.models.ledger import AuditLog

TENANT = uuid.UUID("0193f1c2-0000-7000-8000-000000000001")
WHEN = dt.datetime(2026, 11, 15, 8, 5, 0, 123456, tzinfo=dt.UTC)


def _row(**overrides: object) -> AuditLog:
    values: dict[str, object] = {
        "tenant_id": TENANT,
        "occurred_at": WHEN,
        "actor_type": ActorType.USER,
        "actor_id": uuid.UUID(int=7),
        "action": "payment_proposal.approved",
        "subject_type": "payment_proposal",
        "subject_id": uuid.UUID(int=9),
        "details": {"amount": "78500.00", "step": 2},
        "prev_hash": GENESIS,
    }
    values.update(overrides)
    row = AuditLog(**values)
    row.hash = row_hash(row)
    return row


def test_key_order_and_spacing_do_not_matter() -> None:
    assert canonical_json({"b": 1, "a": {"y": 2, "x": 3}}) == '{"a":{"x":3,"y":2},"b":1}'


def test_arabic_is_kept_readable() -> None:
    assert canonical_json({"name": "النور"}) == '{"name":"النور"}'


def test_hash_is_sha256_of_prev_plus_content() -> None:
    content = {"a": 1}
    expected = hashlib.sha256((GENESIS + '{"a":1}').encode()).hexdigest()
    assert chain_hash(GENESIS, content) == expected


def test_same_row_same_hash_and_time_zone_does_not_matter() -> None:
    dubai = dt.timezone(dt.timedelta(hours=4))
    assert _row().hash == _row(occurred_at=WHEN.astimezone(dubai)).hash


@pytest.mark.parametrize(
    "change",
    [
        {"tenant_id": uuid.UUID(int=1)},
        {"occurred_at": WHEN + dt.timedelta(microseconds=1)},
        {"actor_type": ActorType.SYSTEM},
        {"actor_id": uuid.UUID(int=8)},
        {"action": "payment_proposal.rejected"},
        {"subject_type": "credit_note"},
        {"subject_id": uuid.UUID(int=10)},
        {"details": {"amount": "1.00", "step": 2}},
        {"prev_hash": "f" * 64},
    ],
    ids=lambda c: next(iter(c)),
)
def test_every_field_is_covered(change: dict[str, object]) -> None:
    assert _row(**change).hash != _row().hash
