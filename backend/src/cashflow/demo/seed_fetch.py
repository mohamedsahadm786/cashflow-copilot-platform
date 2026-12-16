"""Fetch the demo seed's input files from S3 into a local folder (6.6, ADR-042).

    python -m cashflow.demo.seed_fetch --prefix seed/ --dest /seed

The cloud seed Job (deploy/helm/cashflow, `seed.enabled`) runs `cashflow.demo.seed` with
CASHFLOW_HOME=/seed. Its inputs are the repository's synthetic corpus (master data, bank
files, MSAs, policies, past disputes) and the recorded section summaries (replay, $0): the
`aws-apply` workflow uploads them under `seed/` of the documents bucket for the session, and
this init step copies them into the Job's emptyDir. Nothing is baked into the image (ADR-036).

Every key must stay under the prefix and resolve inside --dest (no `..`, no absolute path),
so a wrong object name can't write outside the folder. Credentials: the pod's own (Pod
Identity), through the same S3 client settings the app uses.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path, PurePosixPath

import boto3

from cashflow.config import load_settings
from cashflow.storage.objects import s3_client_kwargs


def local_path(dest: Path, prefix: str, key: str) -> Path:
    """Where `key` lands under `dest`; refuses anything that would escape it."""
    if not key.startswith(prefix):
        raise ValueError(f"{key!r} is outside {prefix!r}")
    rel = PurePosixPath(key[len(prefix) :])
    if not rel.parts or rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"unsafe object key {key!r}")
    target = (dest / Path(*rel.parts)).resolve()
    if dest.resolve() not in target.parents:
        raise ValueError(f"unsafe object key {key!r}")
    return target


def fetch(prefix: str, dest: Path) -> int:
    settings = load_settings()
    client = boto3.client("s3", **s3_client_kwargs(settings))
    count = 0
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=settings.s3_bucket, Prefix=prefix
    ):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.endswith("/"):
                continue
            target = local_path(dest, prefix, key)
            target.parent.mkdir(parents=True, exist_ok=True)
            client.download_file(settings.s3_bucket, key, str(target))
            count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch the demo seed inputs from S3")
    parser.add_argument("--prefix", default="seed/")
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args()
    prefix = args.prefix if args.prefix.endswith("/") else args.prefix + "/"
    count = fetch(prefix, args.dest)
    if count == 0:
        print(
            f"no objects under s3://<bucket>/{prefix}: run the aws-apply `up` (it uploads the "
            "seed inputs) before the seed Job"
        )
        return 1
    print(f"fetched {count} objects under {prefix} into {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
