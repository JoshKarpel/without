"""
Writing a site's files to a directory, the shell a build ends in.

The one function in the package that touches the filesystem. Everything it decides
(which file each path becomes, whether two paths collide) is decided before the first
byte is written, so a site that cannot be laid out fails with nothing changed.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path
from pathlib import PurePosixPath
from secrets import token_hex

from without_site.paths import FileFor
from without_site.paths import directory_index
from without_site.paths import segments_of


def write(files: Mapping[str, bytes], directory: Path, *, file_for: FileFor = directory_index) -> None:
    """
    Replace `directory` with a tree holding `files`, each at the file `file_for` names.

    ```python
    write(files, Path("public"))  # /posts/a/ -> public/posts/a/index.html
    write(files, Path("public"), file_for=html_suffix)  # /posts/a/ -> public/posts/a.html
    ```

    How a page's URL becomes a file depends on the host, so it is an argument; the
    default, `directory_index`, is the layout most hosts serve as they are.

    The files are written into a new directory beside `directory`, which then takes its
    place, so a build that fails partway leaves the previous site where it was rather
    than half of a new one. Whatever `directory` held before is deleted, so point it at
    a build's output and nothing else. It refuses a directory holding the working
    directory, which is the likeliest way to point it somewhere else by mistake
    (`Path(".")` for `Path("public")`).

    Raises `ValueError`, before writing anything, for a path that could land outside the
    directory (see `segments_of`), and for two paths that land on one file, such as
    `/a/` and `/a/index.html`, or on a file and a directory, such as `/a` and `/a/b`.
    """
    layout = laid_out(files, file_for)
    target = directory.resolve()
    if Path.cwd().resolve().is_relative_to(target):
        raise ValueError(f"refusing to replace {target}, which holds the working directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = fresh_directory(target)
    try:
        for file, path in layout.items():
            destination = staging.joinpath(file)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(files[path])
        replace_directory(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def laid_out(files: Mapping[str, bytes], file_for: FileFor) -> dict[PurePosixPath, str]:
    """
    The file each path in `files` is written to, refusing any layout that cannot be
    written: a path or a file that could escape the directory, and collisions.

    `file_for` is checked as well as the path it is given, since a custom one could
    return an absolute path or climb out with `..`.
    """
    layout: dict[PurePosixPath, str] = {}
    collisions: list[str] = []
    for path in files:
        segments_of(path)
        file = file_for(path)
        if file.is_absolute() or not file.parts or ".." in file.parts:
            raise ValueError(f"{path!r} lays out as {str(file)!r}, which is not inside the directory")
        if (other := layout.get(file)) is not None:
            collisions.append(f"{other} and {path} are both {file}")
        layout[file] = path
    directories = {parent for file in layout for parent in file.parents}
    collisions.extend(
        f"{path} is {file}, which other paths need as a directory"
        for file, path in layout.items()
        if file in directories
    )
    if collisions:
        raise ValueError("paths collide when laid out as files: " + "; ".join(collisions))
    return layout


def fresh_directory(beside: Path) -> Path:
    """
    A new, empty, hidden directory next to `beside`, on the same filesystem as it.

    The same filesystem is what makes moving it into place a rename rather than a copy.
    It is created with `mkdir` rather than `tempfile.mkdtemp`, which makes its directory
    readable by its owner alone: renamed into place, that would leave the site unreadable
    to a web server running as anyone else.
    """
    fresh = beside.parent / f".{beside.name}.{token_hex(8)}"
    fresh.mkdir()
    return fresh


def replace_directory(replacement: Path, target: Path) -> None:
    """
    Move `replacement` to `target`, deleting what `target` held.

    Two renames rather than one, since a rename cannot replace a directory that has
    contents: the old site moves aside, the new one moves in, and only then is the old
    one deleted. Between the renames `target` briefly does not exist, and a failure
    there (both are renames within one directory, so it takes something like the
    directory's permissions changing mid-build) leaves the old site in a hidden
    directory beside it.
    """
    if not target.exists():
        replacement.rename(target)
        return
    aside = fresh_directory(target)
    target.rename(aside / "previous")
    replacement.rename(target)
    shutil.rmtree(aside)
