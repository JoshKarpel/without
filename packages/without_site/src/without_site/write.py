"""
Writing a site's files to a directory, the shell a build ends in.

The one function in the package that touches the filesystem. Everything it decides
(which file each path becomes, whether two paths collide) is decided before the first
byte is written, so a site that cannot be laid out fails with nothing changed.
"""

from __future__ import annotations

import shutil
import unicodedata
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from pathlib import PurePosixPath
from secrets import token_hex
from tempfile import TemporaryDirectory

from without_site.paths import DIRECTORY_INDEX
from without_site.paths import Layout
from without_site.paths import segments_of


def write(files: Mapping[str, bytes], directory: Path, *, layout: Layout = DIRECTORY_INDEX) -> None:
    """
    Replace `directory` with a tree holding `files`, each at the file `layout` names.

    ```python
    write(files, Path("public"))  # /posts/a/ -> public/posts/a/index.html
    write(files, Path("public"), layout=HTML_SUFFIX)  # /posts/a/ -> public/posts/a.html
    ```

    How a page's URL becomes a file depends on the host, so it is an argument; the
    default, `DIRECTORY_INDEX`, is the layout most hosts serve as they are.

    The files are written into a temporary directory (under `TMPDIR`, by `tempfile`'s
    rules), which takes `directory`'s place only once every file is written, so a build
    that fails partway leaves the previous site where it was and nothing beside it,
    which matters when `directory` sits in a repository. Whatever `directory` held
    before is deleted, so point it at a build's output and nothing else. It refuses a directory holding the working
    directory, which is the likeliest way to point it somewhere else by mistake
    (`Path(".")` for `Path("public")`).

    Raises `ValueError`, before writing anything, for a path that could land outside the
    directory (see `segments_of`), and for two paths that land on one file, such as
    `/a/` and `/a/index.html`, or on a file and a directory, such as `/a` and `/a/b`.
    Files are compared as a case-insensitive filesystem compares them, so `/Logo.png`
    and `/logo.png` collide on every system rather than only on the ones that would
    silently write one over the other.
    """
    placed = laid_out(files, layout.file_for)
    target = directory.resolve()
    if Path.cwd().resolve().is_relative_to(target):
        raise ValueError(f"refusing to replace {target}, which holds the working directory")
    if target.exists() and not target.is_dir():
        raise ValueError(f"refusing to replace {target}, which is not a directory")
    with TemporaryDirectory(prefix="without-site-") as scratch:
        # A directory of its own inside the temporary one, because `TemporaryDirectory`
        # is readable by its owner alone: moved into place, it would leave the site
        # unreadable to a web server running as anyone else. `mkdir` follows the umask.
        built = Path(scratch, "site")
        built.mkdir()
        for parent in {file.parent for file in placed}:
            built.joinpath(parent).mkdir(parents=True, exist_ok=True)
        for file, path in placed.items():
            built.joinpath(file).write_bytes(files[path])
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_directory(built, target)


def laid_out(files: Mapping[str, bytes], file_for: Callable[[str], PurePosixPath]) -> dict[PurePosixPath, str]:
    """
    The file each path in `files` is written to, refusing any layout that cannot be
    written: a path or a file that could escape the directory, and collisions.

    `file_for` is checked as well as the path it is given, since a custom one could
    return an absolute path or climb out with `..`.
    """
    placed: dict[PurePosixPath, str] = {}
    claimed: dict[str, tuple[PurePosixPath, str]] = {}
    collisions: list[str] = []
    for path in files:
        segments_of(path)
        file = file_for(path)
        if file.is_absolute() or not file.parts or ".." in file.parts:
            raise ValueError(f"{path!r} lays out as {str(file)!r}, which is not inside the directory")
        if (earlier := claimed.get(folded(file))) is not None:
            other_file, other = earlier
            collisions.append(
                f"{other} and {path} are both {file}"
                if other_file == file
                else f"{other} and {path} are {other_file} and {file}, one file where case is ignored"
            )
        claimed[folded(file)] = (file, path)
        placed[file] = path
    directories = {folded(parent) for file in placed for parent in file.parents}
    collisions.extend(
        f"{path} is {file}, which other paths need as a directory"
        for file, path in placed.items()
        if folded(file) in directories
    )
    if collisions:
        raise ValueError("paths collide when laid out as files: " + "; ".join(collisions))
    return placed


def folded(file: PurePosixPath) -> str:
    """
    `file` as a filesystem that ignores case and Unicode normalization (APFS, as macOS
    formats it by default) compares names, so two that are one file there collide.

    `casefold` is stricter than any one filesystem's folding (it equates `ß` with `ss`),
    so it may refuse two names a given filesystem keeps apart, which is the direction
    to err in for a check that exists to catch the names one does not.
    """
    return unicodedata.normalize("NFC", str(file).casefold())


def beside(target: Path) -> Path:
    """A hidden, unused name next to `target`, where a rename into or out of it is cheap."""
    return target.parent / f".{target.name}.{token_hex(8)}"


def replace_directory(built: Path, target: Path) -> None:
    """
    Move `built` to `target`, deleting what `target` held.

    `built` first moves to a name beside `target`, which is a rename when the temporary
    directory is on the same filesystem and a copy when it is not (`/tmp` is often a
    `tmpfs`). Then two renames within one directory swap it in, since a rename cannot
    replace a directory that has contents: the old site moves aside, the new one moves
    in, and only then is the old one deleted. A failure in the copy (a full disk) leaves
    a partial hidden directory beside `target`, and one between the renames leaves the
    old site in one; both take a failure in the last moment of a build.
    """
    incoming = beside(target)
    shutil.move(built, incoming)
    if target.exists():
        previous = beside(target)
        target.rename(previous)
        incoming.rename(target)
        shutil.rmtree(previous)
    else:
        incoming.rename(target)
