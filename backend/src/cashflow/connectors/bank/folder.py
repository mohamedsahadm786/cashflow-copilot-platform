"""The laptop's stand-in for a bank's SFTP drop: `var/bank_drop/{tenant slug}/` (BLUEPRINT 2.3).

    source = FolderBankSource(settings.bank_drop_dir, "rimalcrest")
    for f in await source.list_files():  ...  data = await source.download(f)
    await source.finish(f, "processed")          # or "rejected"

It behaves like the SFTP connector of M6 where it matters:
- `list_files` returns only the files waiting in the folder itself (not sub-folders);
- after a file is loaded it is **moved** to `processed/` (or `rejected/` when the bank file
  can't be read), the usual SFTP practice, so the next poll doesn't read it again. If the
  worker dies between loading and moving, the next poll loads it again and the SHA-256
  dedupe (1.7) turns that into a no-op;
- file names come from the listing only, and anything that could leave the folder ("..",
  slashes) is refused, so a crafted name can't reach another tenant's folder.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cashflow.connectors.base import PermanentConnectorError

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
NAME = re.compile(r"^[^/\\\x00]{1,255}$")

Outcome = Literal["processed", "rejected"]


@dataclass(frozen=True, slots=True)
class RemoteFile:
    name: str
    size: int


class FolderBankSource:
    def __init__(self, root: Path, tenant_slug: str) -> None:
        if not SLUG.match(tenant_slug):
            raise PermanentConnectorError("a tenant slug can't be a bank folder name")
        self.folder = root / tenant_slug

    def _path(self, name: str) -> Path:
        if not NAME.match(name) or name in {".", ".."}:
            raise PermanentConnectorError("a bank file name must stay inside its folder")
        return self.folder / name

    async def list_files(self) -> list[RemoteFile]:
        def scan() -> list[RemoteFile]:
            if not self.folder.is_dir():
                return []
            files = (p for p in self.folder.iterdir() if p.is_file())
            return sorted(
                (RemoteFile(p.name, p.stat().st_size) for p in files), key=lambda f: f.name
            )

        return await asyncio.to_thread(scan)

    async def download(self, f: RemoteFile) -> bytes:
        return await asyncio.to_thread(self._path(f.name).read_bytes)

    async def finish(self, f: RemoteFile, outcome: Outcome) -> None:
        """Move the file out of the way. A file already gone (moved by an earlier try) is fine."""

        def move() -> None:
            source = self._path(f.name)
            if not source.exists():
                return
            target_dir = self.folder / outcome
            target_dir.mkdir(exist_ok=True)
            source.replace(target_dir / f.name)

        await asyncio.to_thread(move)
