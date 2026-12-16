"""The seed fetch never writes outside its folder (6.6)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cashflow.demo.seed_fetch import local_path


def test_keys_land_under_the_destination(tmp_path: Path) -> None:
    target = local_path(tmp_path, "seed/", "seed/corpus/master_data.json")
    assert target == (tmp_path / "corpus" / "master_data.json").resolve()


@pytest.mark.parametrize(
    "key", ["seed/../etc/passwd", "seed/corpus/../../x", "other/corpus/a.json", "seed/"]
)
def test_unsafe_keys_are_refused(tmp_path: Path, key: str) -> None:
    with pytest.raises(ValueError):
        local_path(tmp_path, "seed/", key)
