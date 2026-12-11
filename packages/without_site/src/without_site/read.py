"""
Reading a directory of files into a site, the shell a build's static files start from.

The counterpart of `write`: files that are served as they are on disk (a `robots.txt`,
images, fonts) come in as a mapping from URL paths to bytes, so they merge with the
built files like any other part of the site.
"""

from __future__ import annotations

from pathlib import Path

from without_site.paths import is_page
from without_site.paths import segments_of


def read_tree(directory: Path, at: str = "/") -> dict[str, bytes]:
    """
    Every file under `directory`, keyed by its URL path under `at`.

    ```python
    static = read_tree(Path("static"))  # {"/robots.txt": b"...", "/images/logo.png": b"..."}
    fonts = read_tree(Path("fonts"), at="/fonts/")  # {"/fonts/inter.woff2": b"..."}
    files = disjoint(pages, static, fonts)
    ```

    A file's name is its URL path as a browser asks for it once percent-decoding is
    undone, which is how a site's keys are spelled, so `café.txt` is `/café.txt`. Every
    file is read, hidden ones included, since `/.well-known/` is a real place to serve
    from; leave out what should not be served with a comprehension over the result, or
    let `check_media_types` name it. A symlink to a file is read through it, and a
    symlink to a directory is not followed, so a link cycle cannot make it loop.

    The keys come out sorted, so two reads of the same tree give the same mapping in the
    same order. `at` is a directory's URL path, ending in `/`. Raises
    `NotADirectoryError` when `directory` is not one, rather than reading nothing, and
    `ValueError` for a file whose path could not be written back out (see
    `segments_of`).
    """
    if not is_page(at):
        raise ValueError(f"files are read under a directory's path, ending in '/': {at!r}")
    segments_of(at)
    if not directory.is_dir():
        raise NotADirectoryError(f"no directory to read at {directory}")
    files: dict[str, bytes] = {}
    for file in sorted(directory.rglob("*")):
        if not file.is_file():
            continue
        path = f"{at}{file.relative_to(directory).as_posix()}"
        segments_of(path)
        files[path] = file.read_bytes()
    return files
