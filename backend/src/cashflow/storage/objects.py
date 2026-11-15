"""File storage: one small interface over S3-compatible servers (docs/BLUEPRINT.md section 16).

    store = object_store_from_settings(settings)
    await store.put("tenants/{t}/bank/2026-11-04/{sha256}.mt940", data, "text/plain")

- **Laptop:** RustFS in Docker (ADR-022), at `S3_ENDPOINT_URL`. **Cloud:** real S3, with
  `S3_ENDPOINT_URL` empty. Same code, same library (boto3), only the address changes.
- boto3 is synchronous, so each call runs in a worker thread (`asyncio.to_thread`) and never
  blocks the event loop that serves other requests.
- **Keys always start with `tenants/{tenant_id}/`** (the tenant rule in CLAUDE.md). `put()`
  takes the tenant and refuses a key outside that prefix, so one tenant's file can't be
  written into another's folder by a wrong path.
- `MemoryObjectStore` is the same interface in memory, for unit tests.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Protocol

import boto3
from botocore.config import Config

from cashflow.config import Settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


class ObjectStore(Protocol):
    async def put(self, tenant_id: uuid.UUID, key: str, data: bytes, content_type: str) -> None:
        """Write the object. Writing the same key again replaces it (the same bytes, for us:
        our keys contain the content's SHA-256)."""

    async def get(self, tenant_id: uuid.UUID, key: str) -> bytes: ...


def tenant_prefix(tenant_id: uuid.UUID) -> str:
    return f"tenants/{tenant_id}/"


def _check_key(tenant_id: uuid.UUID, key: str) -> None:
    if not key.startswith(tenant_prefix(tenant_id)) or ".." in key.split("/"):
        raise ValueError("an object key must stay inside its tenant's prefix")


class S3ObjectStore:
    def __init__(self, client: S3Client, bucket: str, region: str) -> None:
        self._client, self._bucket, self._region = client, bucket, region

    async def put(self, tenant_id: uuid.UUID, key: str, data: bytes, content_type: str) -> None:
        _check_key(tenant_id, key)
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )

    async def get(self, tenant_id: uuid.UUID, key: str) -> bytes:
        _check_key(tenant_id, key)
        response = await asyncio.to_thread(self._client.get_object, Bucket=self._bucket, Key=key)
        return await asyncio.to_thread(response["Body"].read)

    async def ensure_bucket(self) -> None:
        """Create the bucket if it isn't there (laptop and tests; in the cloud Terraform
        creates it, with versioning and encryption)."""
        existing = await asyncio.to_thread(self._client.list_buckets)
        if self._bucket in {b.get("Name") for b in existing.get("Buckets", [])}:
            return
        if self._region == "us-east-1":  # S3 refuses a LocationConstraint for its default
            await asyncio.to_thread(self._client.create_bucket, Bucket=self._bucket)
        else:
            await asyncio.to_thread(
                self._client.create_bucket,
                Bucket=self._bucket,
                CreateBucketConfiguration={"LocationConstraint": self._region},  # type: ignore[typeddict-item]
            )


class MemoryObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, tenant_id: uuid.UUID, key: str, data: bytes, content_type: str) -> None:
        _check_key(tenant_id, key)
        self.objects[key] = (data, content_type)

    async def get(self, tenant_id: uuid.UUID, key: str) -> bytes:
        _check_key(tenant_id, key)
        return self.objects[key][0]


def object_store_from_settings(settings: Settings) -> S3ObjectStore:
    client: S3Client = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key.get_secret_value(),
        aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        # RustFS (like MinIO) serves buckets as paths: http://host:9000/bucket/key.
        config=Config(
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
        region_name=settings.s3_region,
    )
    return S3ObjectStore(client, settings.s3_bucket, settings.s3_region)
