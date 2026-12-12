"""
Precompressing a site's files at build time, into the sidecar files a host serves to a
client that accepts their coding.

A host that negotiates `content-encoding` from files on disk (nginx's `gzip_static`,
WhiteNoise, `without_asgi.inventory`) serves `app.css.br` to a browser that accepts
brotli, so the slow, thorough compression happens once, here, rather than per request
or per process start. Which files get sidecars, and what they are named, follows
`inventory`'s rules, so a site written with them is served from the sidecars rather
than compressed again in memory.
"""

from __future__ import annotations

import gzip
import mimetypes
from collections.abc import Callable
from collections.abc import Mapping
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from itertools import chain
from os import process_cpu_count
from pathlib import PurePosixPath

import brotli
from without_asgi import sidecar_suffix
from without_asgi.compression import is_compressible

from without_site.files import disjoint
from without_site.paths import DIRECTORY_INDEX
from without_site.paths import Layout

# One whole file's bytes, compressed in one call.
type Compress = Callable[[bytes], bytes]


def brotli_compress(content: bytes) -> bytes:
    """Brotli at its highest quality, 11: slow, which a build pays once."""
    return brotli.compress(content, quality=11)


def zstd_compress(content: bytes) -> bytes:
    """
    Zstandard at level 19, whose window stays within the 8 MB a browser decodes for
    `content-encoding: zstd` (RFC 9659), however large the file.
    """
    return zstd.compress(content, level=19)


def gzip_compress(content: bytes) -> bytes:
    """
    Gzip at level 9, with the header's modification time zeroed, so the same bytes
    always compress to the same sidecar and a rebuild changes nothing it did not have to.
    """
    return gzip.compress(content, compresslevel=9, mtime=0)


# The codings `inventory` serves by default, each at the level worth paying once at
# build time. A host that accepts a coding with no sidecar either compresses it again
# or never offers it, so this covers all three.
BUILD_COMPRESSORS: Mapping[str, Compress] = frozendict(
    {"br": brotli_compress, "zstd": zstd_compress, "gzip": gzip_compress}
)


def with_precompressed(
    files: Mapping[str, bytes],
    compressors: Mapping[str, Compress] = BUILD_COMPRESSORS,
    *,
    layout: Layout = DIRECTORY_INDEX,
) -> dict[str, bytes]:
    """
    `files`, plus a compressed copy of each compressible file beside it, one per coding.

    ```python
    check_media_types(files)
    files = with_precompressed(files)  # adds /style.3f9a1c0b7d2e.css.br, .zst, and .gz
    write(files, Path("public"))
    ```

    `compressors` maps each content coding (as `content-encoding` names it) to the
    function that compresses a whole file into it. A copy is added for a file whose
    media type `without_asgi.inventory` compresses (text, JSON, XML, JavaScript, and the
    rest of `is_compressible`), whose bytes are not already in a coding (`logo.svgz`),
    and for which the coding makes it smaller, since a host does not serve a copy that
    is not. Each copy is named the way `inventory` looks for it (`sidecar_suffix`):
    `.br`, `.zst`, and `.gz`.

    A page's copy goes beside the file `layout` writes it as, so pass the same `layout`
    as to `write`: under `DIRECTORY_INDEX`, `/posts/a/` gets `/posts/a/index.html.br`.
    A layout that writes a copy's path anywhere else raises.

    Call it after `check_media_types`, since `mimetypes` names no type for `.zst`, and
    after `check_links`, which a copy has nothing to add to. The copies come after
    every original in the result, so `write` writes each after the file it encodes, and
    a host comparing modification times sees it as current. Raises `ValueError`, naming
    the paths, when a copy's path is already in `files`.

    The files are compressed in a pool of threads, since brotli, zstd, and zlib release
    the GIL while they work, so each compressor is called from several threads at once:
    a pure function of the bytes, as the built-in ones are, is safe.
    """
    copies: list[tuple[str, Compress, bytes]] = []
    for path, content in files.items():
        file = layout.file_for(path)
        if not precompressible(file):
            continue
        for coding, compress in compressors.items():
            copy = f"/{file}{sidecar_suffix(coding.encode('ascii'))}"
            if layout.file_for(copy) != PurePosixPath(copy[1:]):
                raise ValueError(f"the layout does not write {copy!r} beside {str(file)!r}, where a host looks for it")
            copies.append((copy, compress, content))
    # A few batches per thread rather than a task per copy: a cached compressor returns
    # in about a microsecond, so a task each would cost more than the work.
    size = max(1, len(copies) // (4 * (process_cpu_count() or 1)))
    with ThreadPoolExecutor() as pool:
        batches = pool.map(
            lambda batch: [compress(content) for _, compress, content in batch], batched(copies, size, strict=False)
        )
        compressed = list(chain.from_iterable(batches))
    smaller = {
        copy: encoded
        for (copy, _, content), encoded in zip(copies, compressed, strict=True)
        if len(encoded) < len(content)
    }
    return disjoint(files, smaller)


def precompressible(file: PurePosixPath) -> bool:
    """
    Whether `inventory` serves `file` in a content coding, by the same rule: a media
    type `is_compressible` allows, and bytes not already stored in a coding.
    """
    media_type, coding = mimetypes.guess_file_type(file)
    return coding is None and is_compressible(None if media_type is None else media_type.encode("ascii"))
