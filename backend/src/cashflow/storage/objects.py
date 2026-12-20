"""File storage: one small interface over S3-compatible servers (docs/BLUEPRINT.md section 16).

    store = object_store_from_settings(settings)
    await store.put("tenants/{t}/bank/2026-11-04/{sha256}.mt940", data, "text/plain")

- **Laptop:** RustFS in Docker (ADR-022), at `S3_ENDPOINT_URL`, with a static key pair.
  **Cloud:** real S3, with `S3_ENDPOINT_URL` empty and no keys: the pod's own credentials
  (EKS Pod Identity, ADR-042). Same code, same library (boto3), only the address changes.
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
from typing import TYPE_CHECKING, Any, Protocol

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

    async def delete(self, tenant_id: uuid.UUID, key: str) -> None:
        """Remove the object (P2-11: a deleted or replaced document). A missing key is not
        an error. On a versioned bucket (AWS) this adds a delete marker: the bytes stay in
        the old versions until the bucket's lifecycle rule expires them."""


def tenant_prefix(tenant_id: uuid.UUID) -> str:
    return f"tenants/{tenant_id}/"


def _check_key(tenant_id: uuid.UUID, key: str) -> None:
    if not key.startswith(tenant_prefix(tenant_id)) or ".." in key.split("/"):
        raise ValueError("an object key must stay inside its tenant's prefix")


class S3ObjectStore:
    def __init__(
        self, client: S3Client, bucket: str, region: str, *, managed: bool = False
    ) -> None:
        self._client, self._bucket, self._region = client, bucket, region
        # managed = the bucket belongs to the platform (Terraform on AWS): ensure_bucket()
        # never lists or creates buckets there (the pods' role may not, by design).
        self._managed = managed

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

    async def delete(self, tenant_id: uuid.UUID, key: str) -> None:
        _check_key(tenant_id, key)
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)

    async def ensure_bucket(self) -> None:
        """Create the bucket if it isn't there (laptop and tests; in the cloud Terraform
        creates it, with versioning and encryption, and the app's role can't list buckets)."""
        if self._managed:
            return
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

    async def delete(self, tenant_id: uuid.UUID, key: str) -> None:
        _check_key(tenant_id, key)
        self.objects.pop(key, None)


def s3_client_kwargs(settings: Settings) -> dict[str, Any]:
    """boto3.client("s3", **kwargs) for these settings (6.6, ADR-042).

    - RustFS (S3_ENDPOINT_URL set): its static key pair, path-style addressing
      (http://host:9000/bucket/key; RustFS, like MinIO, serves buckets as paths).
    - AWS (no endpoint): no keys at all, so boto3 walks its default chain and finds the pod's
      short-lived credentials (EKS Pod Identity: AWS_CONTAINER_CREDENTIALS_FULL_URI + token
      file, injected by EKS); virtual-hosted addressing (bucket.s3.<region>.amazonaws.com),
      the only style new S3 features and the S3 gateway endpoint are documented for."""
    path_style = bool(settings.s3_endpoint_url)
    kwargs: dict[str, Any] = {
        "endpoint_url": settings.s3_endpoint_url,
        "region_name": settings.s3_region,
        "config": Config(
            s3={"addressing_style": "path" if path_style else "virtual"},
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    }
    if settings.s3_access_key is not None and settings.s3_secret_key is not None:
        kwargs["aws_access_key_id"] = settings.s3_access_key.get_secret_value()
        kwargs["aws_secret_access_key"] = settings.s3_secret_key.get_secret_value()
    return kwargs


def object_store_from_settings(settings: Settings) -> S3ObjectStore:
    client: S3Client = boto3.client("s3", **s3_client_kwargs(settings))
    # On AWS the bucket is Terraform's (versioned, SSE-KMS, policy): never created by the app.
    return S3ObjectStore(
        client, settings.s3_bucket, settings.s3_region, managed=not settings.s3_endpoint_url
    )
