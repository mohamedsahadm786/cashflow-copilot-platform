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


# ------------------------------------------------------------------ 6.6: Pod Identity on AWS
def test_rustfs_client_uses_its_keys_and_path_style() -> None:
    from cashflow.storage.objects import s3_client_kwargs
    from tests.conftest import make_settings

    kw = s3_client_kwargs(
        make_settings(s3_endpoint_url="http://rustfs:9000", s3_region="us-east-1")
    )
    assert kw["aws_access_key_id"] == "test-access"
    assert kw["aws_secret_access_key"] == "s3-secret-456"  # noqa: S105 (the test value)
    assert kw["config"].s3 == {"addressing_style": "path"}
    assert kw["endpoint_url"] == "http://rustfs:9000"


def test_aws_client_has_no_keys_and_virtual_hosted_style() -> None:
    """No explicit keys: boto3's default chain finds the pod's Pod Identity credentials."""
    from cashflow.storage.objects import s3_client_kwargs
    from tests.conftest import make_settings

    kw = s3_client_kwargs(
        make_settings(s3_access_key=None, s3_secret_key=None, s3_region="eu-north-1")
    )
    assert "aws_access_key_id" not in kw and "aws_secret_access_key" not in kw
    assert kw["endpoint_url"] is None
    assert kw["region_name"] == "eu-north-1"
    assert kw["config"].s3 == {"addressing_style": "virtual"}


async def test_managed_bucket_is_never_listed_or_created() -> None:
    from cashflow.storage.objects import S3ObjectStore

    class NoCalls:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"S3 call {name} on a Terraform-managed bucket")

    await S3ObjectStore(NoCalls(), "b", "eu-north-1", managed=True).ensure_bucket()  # type: ignore[arg-type]
