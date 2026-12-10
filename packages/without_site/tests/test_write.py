from __future__ import annotations

import re
from pathlib import Path
from pathlib import PurePosixPath

import pytest
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import Layout
from without_site import write


def tree(directory: Path) -> dict[str, bytes]:
    """Every file under `directory`, by its relative POSIX path."""
    return {
        file.relative_to(directory).as_posix(): file.read_bytes() for file in directory.rglob("*") if file.is_file()
    }


class FailingSite(dict[str, bytes]):
    """A site whose `/broken/` page raises when it is built, the way a lazy mapping would."""

    def __getitem__(self, path: str) -> bytes:
        if path == "/broken/":
            raise RuntimeError("the page failed to build")
        return super().__getitem__(path)


class WatchedSite(dict[str, bytes]):
    """A site that records what sits beside the output directory each time a page is built."""

    def __init__(self, files: dict[str, bytes], watched: Path) -> None:
        super().__init__(files)
        self.watched = watched
        self.seen: list[list[str]] = []

    def __getitem__(self, path: str) -> bytes:
        self.seen.append(sorted(entry.name for entry in self.watched.iterdir()))
        return super().__getitem__(path)


def test_each_path_is_written_to_the_file_its_layout_names(tmp_path: Path) -> None:
    write({"/": b"home", "/posts/a/": b"post", "/css/style.css": b"css"}, tmp_path / "public")

    assert tree(tmp_path / "public") == {"index.html": b"home", "posts/a/index.html": b"post", "css/style.css": b"css"}


def test_the_layout_is_an_argument(tmp_path: Path) -> None:
    write({"/": b"home", "/posts/a/": b"post"}, tmp_path / "public", layout=HTML_SUFFIX)

    assert tree(tmp_path / "public") == {"index.html": b"home", "posts/a.html": b"post"}


def test_writing_again_replaces_what_the_directory_held(tmp_path: Path) -> None:
    write({"/": b"old", "/gone/": b"gone"}, tmp_path / "public")

    write({"/": b"new"}, tmp_path / "public")

    assert tree(tmp_path / "public") == {"index.html": b"new"}


def test_nothing_is_left_beside_the_directory(tmp_path: Path) -> None:
    write({"/": b"old"}, tmp_path / "public")
    write({"/": b"new"}, tmp_path / "public")

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["public"]


def test_the_site_is_built_away_from_the_directorys_parent(tmp_path: Path) -> None:
    write({"/": b"previous"}, tmp_path / "public")
    site = WatchedSite({"/": b"home", "/about/": b"about"}, watched=tmp_path)

    write(site, tmp_path / "public")

    assert site.seen == [["public"], ["public"]]


def test_the_site_is_built_away_from_the_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    site = WatchedSite({"/": b"home", "/about/": b"about"}, watched=tmp_path / "work")

    write(site, tmp_path / "public")

    assert site.seen == [[], []]


def test_a_build_that_fails_partway_leaves_the_previous_site(tmp_path: Path) -> None:
    write({"/": b"previous"}, tmp_path / "public")

    with pytest.raises(RuntimeError, match="failed to build"):
        write(FailingSite({"/": b"fine", "/broken/": b""}), tmp_path / "public")

    assert tree(tmp_path / "public") == {"index.html": b"previous"}
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["public"]


def test_the_written_directory_has_the_permissions_mkdir_gives(tmp_path: Path) -> None:
    (tmp_path / "reference").mkdir()

    write({"/": b"home"}, tmp_path / "public")

    assert (tmp_path / "public").stat().st_mode == (tmp_path / "reference").stat().st_mode


def test_missing_parent_directories_are_created(tmp_path: Path) -> None:
    write({"/": b"home"}, tmp_path / "out" / "build" / "public")

    assert tree(tmp_path / "out" / "build" / "public") == {"index.html": b"home"}


@pytest.mark.security("pointing write at the working directory would delete the project")
def test_a_directory_holding_the_working_directory_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "project" / "src").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "project" / "src")

    with pytest.raises(ValueError, match="holds the working directory"):
        write({"/": b"home"}, Path(".."))

    assert (tmp_path / "project" / "src").is_dir()


@pytest.mark.parametrize(
    ("files", "collision"),
    [
        ({"/a/": b"", "/a/index.html": b""}, "/a/ and /a/index.html are both a/index.html"),
        ({"/a": b"", "/a/b": b""}, "/a is a, which other paths need as a directory"),
        (
            {"/Logo.png": b"", "/logo.png": b""},
            "/Logo.png and /logo.png are Logo.png and logo.png, one file where case is ignored",
        ),
        (
            {"/caf\u00e9.txt": b"", "/cafe\u0301.txt": b""},
            "/caf\u00e9.txt and /cafe\u0301.txt are caf\u00e9.txt and cafe\u0301.txt, one file where case is ignored",
        ),
        ({"/A": b"", "/a/b": b""}, "/A is A, which other paths need as a directory"),
        (
            {"/a/": b"", "/a/index.html": b"", "/b": b"", "/b/c": b""},
            "/a/ and /a/index.html are both a/index.html; /b is b, which other paths need as a directory",
        ),
    ],
)
def test_paths_that_collide_as_files_are_named_before_anything_is_written(
    tmp_path: Path, files: dict[str, bytes], collision: str
) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(f'paths collide when laid out as files: {collision}')}$"):
        write(files, tmp_path / "public")

    assert not (tmp_path / "public").exists()


@pytest.mark.security("a custom layout cannot write outside the directory")
@pytest.mark.parametrize("file", ["/etc/passwd", "../outside", "."])
def test_a_layout_naming_a_file_outside_the_directory_is_refused(tmp_path: Path, file: str) -> None:
    with pytest.raises(
        ValueError, match=f"^{re.escape(f"'/' lays out as {file!r}, which is not inside the directory")}$"
    ):
        write({"/": b""}, tmp_path / "public", layout=Layout(lambda path: PurePosixPath(file), DIRECTORY_INDEX.url_for))

    assert sorted(entry.name for entry in tmp_path.iterdir()) == []


def test_a_target_that_is_a_file_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    (tmp_path / "public").write_bytes(b"not a site")

    with pytest.raises(ValueError, match="which is not a directory"):
        write({"/": b"home"}, tmp_path / "public")

    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["public"]
    assert (tmp_path / "public").read_bytes() == b"not a site"
