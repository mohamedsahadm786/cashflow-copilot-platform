"""The agent's rules without a machine (stdlib unittest): only the fixed verbs, only the exact
bundle, nothing private in a log."""

from __future__ import annotations

import io
import sys
import tarfile
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import agent

ID = "20270103-101500-status"


class Jobs(unittest.TestCase):
    def test_good(self) -> None:
        self.assertEqual(agent.check({"id": ID, "verb": "status"}), (ID, "status", []))
        args = ["copies/20270103-101500", "live"]
        self.assertEqual(agent.check({"id": ID, "verb": "restore", "args": args})[2], args)

    def test_refused(self) -> None:
        for job in (
            [],
            {"id": ID, "verb": "sh"},
            {"id": "../x", "verb": "status"},
            {"id": ID, "verb": "status", "args": ["x"]},
            {"id": ID, "verb": "stop", "args": ["jobs; reboot"]},
            {"id": ID, "verb": "stop", "args": [["jobs"]]},
            {"id": ID, "verb": "restore", "args": ["copies/../../etc", "live"]},
            {"id": ID, "verb": "restore", "args": ["copies/20270103-101500\n", "live"]},
        ):
            with self.subTest(job=job), self.assertRaises(ValueError):
                agent.check(job)

    def test_scrub(self) -> None:
        text = agent.scrub(
            'from someone@example.com password=hunter2 "api_key": "abc" postgres://u:pw@h/db sk-abcdefghijklmnopqrst'
        )
        for secret in ("someone", "hunter2", "abc", ":pw@", "sk-"):
            self.assertNotIn(secret, text.replace("<e-mail>", ""))


class Bundles(unittest.TestCase):
    def archive(self, folder: Path, name: str) -> Path:
        path = folder / "b.tgz"
        with tarfile.open(path, "w:gz") as tar:
            info = tarfile.TarInfo(name)
            info.size = 2
            tar.addfile(info, io.BytesIO(b"hi"))
        return path

    def test_checksum(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self.archive(Path(tmp), "compose.yaml")
            releases = Path(tmp) / "r"
            with self.assertRaises(ValueError):
                agent.unpack(path, "0" * 64, releases)
            self.assertFalse(releases.exists())
            good = agent.unpack(path, sha256(path.read_bytes()).hexdigest(), releases)
            self.assertEqual((good / "compose.yaml").read_bytes(), b"hi")

    def test_no_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self.archive(Path(tmp), "../evil")
            with self.assertRaises(tarfile.TarError):
                agent.unpack(path, sha256(path.read_bytes()).hexdigest(), Path(tmp) / "r")


if __name__ == "__main__":
    unittest.main()
