from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from without_site import read_tree


def test_each_file_is_keyed_by_its_url_path(tmp_path: Path) -> None:
    (tmp_path / "images").mkdir()
    (tmp_path / "robots.txt").write_bytes(b"User-agent: *\n")
    (tmp_path / "images" / "logo.png").write_bytes(b"\x89PNG")

    assert read_tree(tmp_path) == {"/images/logo.png": b"\x89PNG", "/robots.txt": b"User-agent: *\n"}


def test_files_are_read_under_the_given_path(tmp_path: Path) -> None:
    (tmp_path / "inter.woff2").write_bytes(b"font")

    assert read_tree(tmp_path, at="/assets/fonts/") == {"/assets/fonts/inter.woff2": b"font"}


def test_the_keys_come_out_sorted(tmp_path: Path) -> None:
    for name in ("c.txt", "a.txt", "b.txt"):
        (tmp_path / name).write_bytes(name.encode())

    assert list(read_tree(tmp_path)) == ["/a.txt", "/b.txt", "/c.txt"]


def test_a_name_is_the_decoded_url_path(tmp_path: Path) -> None:
    (tmp_path / "café menu.txt").write_bytes(b"menu")

    assert read_tree(tmp_path) == {"/café menu.txt": b"menu"}


def test_hidden_files_are_read(tmp_path: Path) -> None:
    (tmp_path / ".well-known").mkdir()
    (tmp_path / ".well-known" / "security.txt").write_bytes(b"Contact: x")

    assert read_tree(tmp_path) == {"/.well-known/security.txt": b"Contact: x"}


def test_an_empty_directory_reads_as_nothing(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()

    assert read_tree(tmp_path) == {}


def test_a_symlinked_file_is_read_through_and_a_symlinked_directory_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "shared.txt").write_bytes(b"shared")
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "linked.txt").symlink_to(tmp_path / "elsewhere" / "shared.txt")
    (tmp_path / "static" / "loop").symlink_to(tmp_path / "static")

    assert read_tree(tmp_path / "static") == {"/linked.txt": b"shared"}


@pytest.mark.parametrize("missing", ["absent", "file.txt"])
def test_a_path_that_is_not_a_directory_is_refused(tmp_path: Path, missing: str) -> None:
    (tmp_path / "file.txt").write_bytes(b"")

    with pytest.raises(NotADirectoryError, match=f"^{re.escape(f'no directory to read at {tmp_path / missing}')}$"):
        read_tree(tmp_path / missing)


@pytest.mark.parametrize("at", ["/fonts", "fonts/", "/a/../"])
def test_a_prefix_that_is_not_a_directorys_url_path_is_refused(tmp_path: Path, at: str) -> None:
    with pytest.raises(ValueError, match=r"^files are read under a directory's path|^a site path"):
        read_tree(tmp_path, at=at)


# Windows cannot name a file with a backslash, which it reads as a separator. Excluded
# from the coverage gate because no single platform runs both arms.
if sys.platform != "win32":  # pragma: no cover

    def test_a_name_a_site_path_cannot_hold_is_refused(tmp_path: Path) -> None:
        (tmp_path / "back\\slash.txt").write_bytes(b"")

        with pytest.raises(ValueError, match="holds no backslash"):
            read_tree(tmp_path)
