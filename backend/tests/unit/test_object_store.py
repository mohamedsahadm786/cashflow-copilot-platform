"""The storage key rules (BLUEPRINT 16) and the in-memory store used by unit tests."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest

from cashflow.bankfiles import StatementDTO
from cashflow.bankfiles.ingest import object_key
from cashflow.db.enums import BankFileFormat
from cashflow.storage.objects import MemoryObjectStore

T = uuid.UUID("7f3a0000-0000-4000-8000-000000000001")
SHA = "9f3c" + "0" * 60


def stmt(fmt: BankFileFormat) -> StatementDTO:
    return StatementDTO(
        fmt, "AE070330000110123456001", "AED", dt.date(2026, 11, 4), Decimal(0), Decimal(0), ()
    )


@pytest.mark.parametrize(
    ("fmt", "ext"),
    [(BankFileFormat.MT940, "mt940"), (BankFileFormat.CAMT053, "xml"), (BankFileFormat.CSV, "csv")],
)
def test_bank_file_key_follows_the_blueprint(fmt: BankFileFormat, ext: str) -> None:
    assert object_key(T, stmt(fmt), SHA) == f"tenants/{T}/bank/2026-11-04/{SHA}.{ext}"


async def test_memory_store_round_trip() -> None:
    store = MemoryObjectStore()
    await store.put(T, f"tenants/{T}/bank/x.csv", b"data", "text/csv")
    assert await store.get(T, f"tenants/{T}/bank/x.csv") == b"data"


@pytest.mark.parametrize(
    "key",
    [
        f"tenants/{uuid.uuid4()}/bank/x.csv",  # another tenant's folder
        "bank/x.csv",  # no tenant prefix at all
        f"tenants/{T}/../{uuid.uuid4()}/x.csv",  # climbing out of the folder
    ],
    ids=["other-tenant", "no-prefix", "dot-dot"],
)
async def test_a_key_outside_the_tenant_prefix_is_refused(key: str) -> None:
    store = MemoryObjectStore()
    with pytest.raises(ValueError, match="prefix"):
        await store.put(T, key, b"data", "text/csv")
    assert store.objects == {}
