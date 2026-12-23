import os
from pathlib import Path

import pytest
from without_watch import LOCAL
from without_watch.local import listed


def test_a_file_stats_with_its_size_and_inode(tmp_path: Path) -> None:
    written = tmp_path / "written.txt"
    written.write_bytes(b"seven b")

    found = LOCAL.stat(written)

    assert found is not None
    assert (found.size, found.inode, found.is_dir) == (7, written.stat().st_ino, False)


def test_a_directory_lstats_as_a_directory(tmp_path: Path) -> None:
    found = LOCAL.lstat(tmp_path)

    assert found is not None
    assert found.is_dir


@pytest.mark.parametrize("missing", [Path("gone"), Path("file.txt") / "under"])
def test_a_path_that_is_not_there_stats_as_none(tmp_path: Path, missing: Path) -> None:
    (tmp_path / "file.txt").write_text("a file, not a directory")

    assert (LOCAL.stat(tmp_path / missing), LOCAL.lstat(tmp_path / missing)) == (None, None)


def test_a_listing_names_each_child_with_its_entry(tmp_path: Path) -> None:
    (tmp_path / "inner").mkdir()
    (tmp_path / "file.txt").write_bytes(b"four")

    listing = LOCAL.scandir(tmp_path)

    assert listing is not None
    assert {name: (entry.is_dir, entry.inode) for name, entry in listing} == {
        "inner": (True, (tmp_path / "inner").stat().st_ino),
        "file.txt": (False, (tmp_path / "file.txt").stat().st_ino),
    }


@pytest.mark.parametrize("listed", [Path("gone"), Path("file.txt")])
def test_listing_a_path_that_is_not_a_directory_is_none(tmp_path: Path, listed: Path) -> None:
    (tmp_path / "file.txt").write_text("a file, not a directory")

    assert LOCAL.scandir(tmp_path / listed) is None


def test_a_child_removed_between_the_listing_and_its_stat_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "removed.txt").write_text("listed, then removed before its stat")
    with os.scandir(tmp_path) as listing:
        (found,) = list(listing)
    (tmp_path / "removed.txt").unlink()

    assert listed(found) is None
