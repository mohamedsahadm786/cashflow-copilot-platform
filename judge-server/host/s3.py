#!/usr/bin/env python3
"""s3.py get <bucket> <prefix> <folder> | put <folder> <bucket> <prefix>: one flat folder."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> None:
    import boto3

    s3 = boto3.client("s3")
    verb = sys.argv[1]
    if verb == "get":
        bucket, prefix, folder = sys.argv[2], sys.argv[3].rstrip("/") + "/", Path(sys.argv[4])
        folder.mkdir(parents=True, exist_ok=True)
        n = 0
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(prefix) :]
                if not name or "/" in name or name.startswith("."):
                    continue
                s3.download_file(bucket, obj["Key"], str(folder / name))
                n += 1
        if not n:
            sys.exit(f"nothing under {prefix}")
        print(f"{n} files downloaded")
    elif verb == "put":
        folder, bucket, prefix = Path(sys.argv[2]), sys.argv[3], sys.argv[4].rstrip("/") + "/"
        files = sorted(p for p in folder.iterdir() if p.is_file())
        for path in files:
            s3.upload_file(str(path), bucket, prefix + path.name)
        print(f"{len(files)} files uploaded")
    else:
        sys.exit("get or put")


if __name__ == "__main__":
    main()
