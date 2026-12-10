"""
Functions over a site's files, a mapping from URL paths to bytes, before it is written.

Each takes or returns that mapping (or a value headed for it) and does no I/O, so a
build script calls them in whatever order its own data dictates.
"""

from __future__ import annotations

import mimetypes
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256

from without_site.paths import is_page
from without_site.paths import segments_of

# How many hex digits of a file's SHA-256 its fingerprinted path carries: 48 bits, so an
# edit that leaves the fingerprint unchanged, and a browser serving the stale copy, is
# a one-in-hundreds-of-trillions event rather than a plausible one.
FINGERPRINT_LENGTH = 12


def disjoint[V](*mappings: Mapping[str, V]) -> dict[str, V]:
    """
    Merge `mappings` into one, raising if any path appears in more than one of them.

    `a | b` keeps `b`'s value for a path both hold, which is right when a hand-written
    page replaces a generated one and a silent bug when two posts share a slug. This is
    the merge for the second case, so each merge in a build says which it means.

    ```python
    files = disjoint(pages, assets, {"/feed.xml": feed})
    ```

    The error names every repeated path, not only the first, so one run shows the whole
    collision. It works over any values, so pages held as trees merge the same way.
    """
    merged: dict[str, V] = {}
    repeated: list[str] = []
    for mapping in mappings:
        for path, value in mapping.items():
            if path in merged:
                repeated.append(path)
            merged[path] = value
    if repeated:
        raise ValueError(f"paths appear in more than one mapping: {', '.join(dict.fromkeys(repeated))}")
    return merged


@dataclass(frozen=True, slots=True)
class Hashed:
    """
    A file's bytes and the path that fingerprints them, from `hashed`.

    One value rather than a path alone, so the bytes a script writes are the bytes the
    path was computed from: `{style.path: style.content}`.
    """

    path: str
    content: bytes


def hashed(path: str, content: bytes) -> Hashed:
    """
    `content` at `path` with a fingerprint of its bytes in the file's name:
    `/style.css` becomes `/style.3f9a1c0b7d2e.css`.

    ```python
    style = hashed("/style.css", Path("style.css").read_bytes())
    page = layout(..., stylesheet=style.path)
    files = disjoint(pages, {style.path: style.content})
    ```

    The path changes exactly when the bytes do, so a host can tell browsers to cache it
    forever (`without_asgi.IMMUTABLE_CACHE_CONTROL`), and a page that links to it is
    built after it, with the final URL in hand. A page is not fingerprinted, since its
    URL is the one people link to, so a path ending in `/` raises.

    The fingerprint goes before the suffixes a host reads the file's type from (see
    `fingerprinted`), so the fingerprinted file is served as the original would be.
    """
    if is_page(path):
        raise ValueError(f"a page's URL is not fingerprinted: {path!r}")
    segments_of(path)
    directory, _, name = path.rpartition("/")
    fingerprint = sha256(content).hexdigest()[:FINGERPRINT_LENGTH]
    return Hashed(f"{directory}/{fingerprinted(name, fingerprint)}", content)


def fingerprinted(name: str, fingerprint: str) -> str:
    """
    `name` with `fingerprint` inserted before the suffixes that name its media type and
    content coding.

    `mimetypes` reads a name from the end: a content coding first (`.gz`, `.br`), then the
    media type from the suffix before it. So the fingerprint goes before both, giving
    `bundle.3f9a.tar.gz` rather than `bundle.tar.3f9a.gz`, which names no media type at
    all, and `jquery-3.7.1.min.3f9a.js` rather than splitting the version number, as
    inserting before the *first* suffix would. A name with no suffix, or a dotfile, has
    the fingerprint appended.
    """
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        return f"{name}.{fingerprint}"
    if f".{suffix}" in mimetypes.encodings_map:
        inner_stem, inner_dot, inner_suffix = stem.rpartition(".")
        if inner_dot and inner_stem:
            return f"{inner_stem}.{fingerprint}.{inner_suffix}.{suffix}"
    return f"{stem}.{fingerprint}.{suffix}"


def check_media_types(paths: Iterable[str]) -> None:
    """
    Raise naming every path in `paths` whose extension names no media type.

    A host decides each file's `content-type` from its extension, so a file whose
    extension names none goes out as `application/octet-stream`, and a browser
    downloads what was meant to be shown. The guess is the standard library's
    `mimetypes.guess_file_type`, which is what `without_asgi.inventory` serves by, so
    the dev server and this check agree. A page (a path ending in `/`) is HTML.

    It is a check the author calls rather than a refusal in `write`, because some such
    files are deliberate: a host reads `/CNAME` or `/_redirects` as configuration rather
    than serving it. Check the files a browser fetches, then add those.
    """
    unknown = [path for path in paths if not is_page(path) and mimetypes.guess_file_type(path)[0] is None]
    if unknown:
        raise ValueError(f"no media type for these paths' extensions: {', '.join(unknown)}")
