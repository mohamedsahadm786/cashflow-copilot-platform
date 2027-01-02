#!/usr/bin/env python3
"""The judge server's agent: does a FIXED set of verbs, never arbitrary commands.

It looks every few seconds for job files in s3://<ops bucket>/jobs/<id>.json, written by the
reviewed GitHub workflow (this machine's role may read that folder, never write it):

    {"id": "20270103-101500-status", "verb": "status", "args": []}

`deploy` also names a bundle (this folder, packed) and its SHA-256; the agent checks the
checksum before it unpacks anything. Every other verb runs host/manage.sh <verb> [args] from
the deployed bundle. Output goes to logs/<id>.log and results/<id>.json. The workflow prints
that log in a PUBLIC place, so e-mail addresses and long tokens are blanked here.

Standard library + boto3 (Ubuntu's python3-boto3). Runs as root under systemd.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

POLL_S = 8
MAX_JOB_S = 90 * 60
BASE = Path("/opt/judge-server")
DONE = Path("/var/lib/judge-agent/done")
ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z]+$")
# verb -> what each argument may look like (nothing else ever reaches the shell script)
VERBS: dict[str, list[str]] = {
    "deploy": [],
    "restore": [r"(copies|backups)/[0-9]{8}-[0-9]{6}", r"rehearsal|live"],
    "start": [],
    "stop": [r"all|jobs"],
    "backup": [],
    "status": [],
    "measure": [],
    "diagnose": [],
}
SECRETISH = [
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<e-mail>"),
    (re.compile(r"(?i)((?:password|secret|token|key|authorization)[\"']?\s*[:=]\s*)\S+"), r"\1<hidden>"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://<login>@"),
    (re.compile(r"\b(?:sk|ya29|eyJ)[A-Za-z0-9._-]{16,}"), "<token>"),
]


def scrub(text: str) -> str:
    for pattern, put in SECRETISH:
        text = pattern.sub(put, text)
    return text


def check(job: object) -> tuple[str, str, list[str]]:
    """(id, verb, args) of a valid job, else ValueError."""
    if not isinstance(job, dict):
        raise ValueError("not a job")
    job_id, verb, args = job.get("id"), job.get("verb"), job.get("args", [])
    if not isinstance(job_id, str) or not ID.match(job_id):
        raise ValueError("bad id")
    if not isinstance(verb, str) or verb not in VERBS:
        raise ValueError(f"unknown verb {verb!r}")
    wanted = VERBS[verb]
    if not isinstance(args, list) or len(args) != len(wanted):
        raise ValueError(f"{verb} takes {len(wanted)} argument(s)")
    for value, pattern in zip(args, wanted):
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError(f"{verb}: argument not allowed")
    return job_id, verb, list(args)


def unpack(archive: Path, sha256: str, releases: Path) -> Path:
    """The bundle, only if it is exactly the one the job names."""
    got = hashlib.sha256(archive.read_bytes()).hexdigest()
    if got != sha256:
        raise ValueError("the bundle's SHA-256 does not match the job: nothing unpacked")
    target = releases / sha256[:16]
    if not target.exists():
        part = releases / (sha256[:16] + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(part, filter="data")  # no absolute paths, links out or devices
        part.rename(target)
    return target


class Agent:
    def __init__(self, s3: object, bucket: str) -> None:
        self.s3 = s3
        self.bucket = bucket

    def put(self, key: str, text: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=text.encode())  # type: ignore[attr-defined]

    def pending(self) -> list[str]:
        out = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(  # type: ignore[attr-defined]
            Bucket=self.bucket, Prefix="jobs/"
        ):
            out += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith(".json")]
        return sorted(k for k in out if not (DONE / Path(k).stem).exists())

    def deploy(self, job: dict[str, object]) -> Path:
        key, sha = str(job.get("bundle")), str(job.get("sha256"))
        if not re.fullmatch(r"bundles/[0-9a-f]{64}\.tgz", key) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("deploy needs a bundle and its SHA-256")
        archive = BASE / "bundle.tgz"
        BASE.mkdir(parents=True, exist_ok=True)
        self.s3.download_file(self.bucket, key, str(archive))  # type: ignore[attr-defined]
        target = unpack(archive, sha, BASE / "releases")
        link = BASE / "current.new"
        link.unlink(missing_ok=True)
        link.symlink_to(target)
        link.replace(BASE / "current")
        return target

    def run(self, key: str) -> None:
        body = self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()  # type: ignore[attr-defined]
        stem = Path(key).stem
        # Marked first: a job that kills the machine must not run again after every boot.
        (DONE / stem).write_text(time.strftime("%FT%TZ", time.gmtime()))
        try:
            job = json.loads(body)
            job_id, verb, args = check(job)
            if job_id != stem:
                raise ValueError("the id is not the file's name")
            if verb == "deploy":
                self.deploy(job)
        except (ValueError, OSError, tarfile.TarError) as exc:
            self.put(f"logs/{stem}.log", scrub(f"REFUSED: {exc}\n"))
            self.put(f"results/{stem}.json", json.dumps({"id": stem, "exit": 2}))
            return
        self.execute(job_id, verb, args)

    def execute(self, job_id: str, verb: str, args: list[str]) -> None:
        script = BASE / "current" / "host" / "manage.sh"
        lines: list[str] = []
        if not script.exists():
            self.put(f"logs/{job_id}.log", "nothing is deployed yet: run `deploy` first\n")
            self.put(f"results/{job_id}.json", json.dumps({"id": job_id, "exit": 2}))
            return
        proc = subprocess.Popen(
            ["/bin/bash", str(script), verb, *args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        )
        finished = threading.Event()

        def upload() -> None:
            while not finished.wait(10):
                try:
                    self.put(f"logs/{job_id}.log", "".join(lines))
                except Exception as exc:  # noqa: BLE001  (a lost log line must not stop the job)
                    print(f"log upload: {type(exc).__name__}", file=sys.stderr)

        threading.Thread(target=upload, daemon=True).start()
        killer = threading.Timer(MAX_JOB_S, proc.kill)
        killer.start()
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(scrub(line))
            print(lines[-1], end="", flush=True)
        code = proc.wait()
        killer.cancel()
        finished.set()
        self.put(f"logs/{job_id}.log", "".join(lines) + f"exit {code}\n")
        self.put(f"results/{job_id}.json", json.dumps({"id": job_id, "exit": code}))
        if verb == "deploy" and code == 0:
            self.update_self()

    def update_self(self) -> None:
        new = BASE / "current" / "host" / "agent.py"
        here = Path(__file__).resolve()
        if new.read_bytes() != here.read_bytes():
            shutil.copyfile(new, here)
            print("agent updated: restarting", flush=True)
            sys.exit(0)  # systemd starts the new one


def main() -> None:
    import boto3
    from botocore.config import Config

    DONE.mkdir(parents=True, exist_ok=True)
    s3 = boto3.client("s3", config=Config(connect_timeout=5, read_timeout=60, retries={"max_attempts": 5}))
    agent = Agent(s3, os.environ["OPS_BUCKET"])
    print("agent ready", flush=True)
    while True:
        try:
            for key in agent.pending():
                agent.run(key)
        except Exception as exc:  # noqa: BLE001  (keep serving: S3 or the network may blink)
            print(f"agent: {type(exc).__name__}: {scrub(str(exc))}", file=sys.stderr, flush=True)
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
