"""
URL paths, the keys of a site, and the file each one is written to.

A site's keys are URL paths as a browser asks for them once percent-decoding is
undone: `/`, `/posts/hello/`, `/style.css`. A path ending in `/` is an HTML page. How a
page is laid out as a file depends on the host, so it is a function `write` takes
(`directory_index` or `html_suffix`) rather than a decision made here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePosixPath

# How a URL path becomes a file path under the written directory. Given a path `write`
# has already proven safe, it returns a relative path; a custom one is checked again,
# since it could return anything.
type FileFor = Callable[[str], PurePosixPath]

# The file a page's own URL (`/` or `/posts/hello/`) is written as, under
# `directory_index`, and the suffix `html_suffix` gives a page in its place.
INDEX_FILE = "index.html"
PAGE_SUFFIX = ".html"


def segments_of(path: str) -> tuple[str, ...]:
    """
    The segments of a URL path, refusing any that could write outside the site.

    The keys of a site are written as files, so a key is a file path in disguise: `..`
    climbs out of the output directory, and an empty or `.` segment names the same file
    as another key under a different spelling. A backslash is a separator on Windows and
    a NUL ends the name at the operating system, so both are refused rather than written
    as something other than what the key says.

    A page's trailing `/` is not a segment: `/posts/hello/` and `/posts/hello` both
    give `("posts", "hello")`, and the caller tells them apart by the slash.
    """
    if not path.startswith("/"):
        raise ValueError(f"a site path starts with '/': {path!r}")
    if "\\" in path or "\0" in path:
        raise ValueError(f"a site path holds no backslash or NUL: {path!r}")
    if path == "/":
        return ()
    # Only `/` itself has no segments: `//` strips to an empty one, which is refused below
    # rather than read as a second spelling of `/`.
    inner = path[1:-1] if path.endswith("/") else path[1:]
    segments = tuple(inner.split("/"))
    for segment in segments:
        if segment in ("", ".", ".."):
            raise ValueError(f"a site path has no empty, '.', or '..' segment: {path!r}")
    return segments


def is_page(path: str) -> bool:
    """Whether `path` names an HTML page, which a site writes as a path ending in `/`."""
    return path.endswith("/")


def directory_index(path: str) -> PurePosixPath:
    """
    A page as `index.html` in a directory of its own: `/posts/hello/` to
    `posts/hello/index.html`, and `/` to `index.html`.

    The layout most static hosts serve with no configuration, and the one
    `without_asgi.inventory` serves with `index="index.html"`. Any other path is written
    as itself (`/style.css` to `style.css`).
    """
    segments = segments_of(path)
    if is_page(path):
        return PurePosixPath(*segments, INDEX_FILE)
    return PurePosixPath(*segments)


def html_suffix(path: str) -> PurePosixPath:
    """
    A page as a file named for it: `/posts/hello/` to `posts/hello.html`, and `/` to
    `index.html`.

    For a host that serves `/posts/hello` from `posts/hello.html`. Any other path is
    written as itself.
    """
    segments = segments_of(path)
    if not segments:
        return PurePosixPath(INDEX_FILE)
    if is_page(path):
        return PurePosixPath(*segments[:-1], f"{segments[-1]}{PAGE_SUFFIX}")
    return PurePosixPath(*segments)
