"""The laptop's bank drop folder (the SFTP stand-in), on a temporary directory."""

from __future__ import annotations

from pathlib import Path

import pytest

from cashflow.connectors.bank.folder import FolderBankSource, RemoteFile
from cashflow.connectors.base import PermanentConnectorError


@pytest.fixture
def drop(tmp_path: Path) -> FolderBankSource:
    folder = tmp_path / "rimalcrest"
    folder.mkdir()
    (folder / "b.mt940").write_bytes(b"bb")
    (folder / "a.csv").write_bytes(b"a")
    (folder / "processed").mkdir()  # a sub-folder is not a waiting file
    return FolderBankSource(tmp_path, "rimalcrest")


async def test_lists_only_waiting_files_by_name(drop: FolderBankSource) -> None:
    assert await drop.list_files() == [RemoteFile("a.csv", 1), RemoteFile("b.mt940", 2)]


async def test_a_finished_file_is_moved_out_of_the_drop(drop: FolderBankSource) -> None:
    f = RemoteFile("b.mt940", 2)
    assert await drop.download(f) == b"bb"
    await drop.finish(f, "processed")
    await drop.finish(f, "processed")  # a retry after the move: nothing left to do
    await drop.finish(RemoteFile("a.csv", 1), "rejected")
    assert await drop.list_files() == []
    assert (drop.folder / "processed" / "b.mt940").read_bytes() == b"bb"
    assert (drop.folder / "rejected" / "a.csv").exists()


async def test_a_missing_folder_is_an_empty_drop(tmp_path: Path) -> None:
    assert await FolderBankSource(tmp_path, "new-tenant").list_files() == []


@pytest.mark.parametrize("name", ["../other/x.mt940", "..", "a/b", "a\\b"])
async def test_a_name_that_leaves_the_folder_is_refused(drop: FolderBankSource, name: str) -> None:
    with pytest.raises(PermanentConnectorError):
        await drop.download(RemoteFile(name, 1))


@pytest.mark.parametrize("slug", ["../x", "Rimalcrest", "", "a/b"])
def test_a_slug_that_isnt_a_plain_name_is_refused(tmp_path: Path, slug: str) -> None:
    with pytest.raises(PermanentConnectorError):
        FolderBankSource(tmp_path, slug)
