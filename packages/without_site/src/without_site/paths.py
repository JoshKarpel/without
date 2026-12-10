"""
URL paths, the keys of a site, and the file each one is written to.

A site's keys are URL paths as a browser asks for them once percent-decoding is
undone: `/`, `/posts/hello/`, `/style.css`. A path ending in `/` is an HTML page. How a
page is laid out as a file, and which URL the host then serves it at, depends on the
host, so it is a `Layout` that `write` and `check_links` take rather than a decision
made here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True, slots=True)
class Layout:
    """
    How a host serves a site: the file each path is written as, and the URL each path is
    then served at.

    One value rather than two arguments, because the two halves describe the same host
    and have to agree: `write` lays the files out by `file_for`, and `check_links`
    resolves links against `url_for`. `DIRECTORY_INDEX` and `HTML_SUFFIX` are the
    layouts static hosts serve; a host with another convention takes a `Layout` of your
    own.

    `file_for` returns a relative path, and `write` refuses one that is absolute or
    climbs out with `..`. `url_for` returns the URL a link to the path has to use, and
    is the identity for a path that is not a page under both built-in layouts.
    """

    file_for: Callable[[str], PurePosixPath]
    url_for: Callable[[str], str]


# The file a page's own URL (`/` or `/posts/hello/`) is written as, under
# `DIRECTORY_INDEX`, and the suffix `HTML_SUFFIX` gives a page in its place.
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


def directory_index_file(path: str) -> PurePosixPath:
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


def html_suffix_file(path: str) -> PurePosixPath:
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


def directory_index_url(path: str) -> str:
    """The path itself: a host serves `posts/hello/index.html` at `/posts/hello/`."""
    return path


def html_suffix_url(path: str) -> str:
    """
    A page's path without its trailing slash, since a host serves `posts/hello.html` at
    `/posts/hello`; `/` and any path that is not a page stay as they are.
    """
    return path if path == "/" else path.removesuffix("/")


# A page in a directory of its own, served at its path with the trailing slash.
DIRECTORY_INDEX = Layout(file_for=directory_index_file, url_for=directory_index_url)

# A page as a file named for it, served at its path without the trailing slash.
HTML_SUFFIX = Layout(file_for=html_suffix_file, url_for=html_suffix_url)
