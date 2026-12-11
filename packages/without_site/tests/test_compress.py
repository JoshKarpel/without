from __future__ import annotations

import gzip
import logging
import re
from compression import zstd
from pathlib import Path
from pathlib import PurePosixPath

import brotli
import pytest
from without_asgi import inventory
from without_site import BUILD_COMPRESSORS
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import Layout
from without_site import with_precompressed
from without_site import write

STYLE = b"body { margin: 0 auto; max-width: 40rem; }\n" * 20
PAGE = b"<!doctype html><p>" + b"A page with enough text to be worth compressing. " * 20 + b"</p>"


def test_each_coding_adds_a_copy_beside_the_file_that_decodes_to_it() -> None:
    files = with_precompressed({"/style.css": STYLE})

    assert list(files) == ["/style.css", "/style.css.br", "/style.css.zst", "/style.css.gz"]
    assert brotli.decompress(files["/style.css.br"]) == STYLE
    assert zstd.decompress(files["/style.css.zst"]) == STYLE
    assert gzip.decompress(files["/style.css.gz"]) == STYLE


@pytest.mark.parametrize(
    ("layout", "page", "copy"),
    [
        (DIRECTORY_INDEX, "/posts/a/", "/posts/a/index.html.gz"),
        (HTML_SUFFIX, "/posts/a/", "/posts/a.html.gz"),
        (DIRECTORY_INDEX, "/", "/index.html.gz"),
        (HTML_SUFFIX, "/", "/index.html.gz"),
    ],
)
def test_a_pages_copy_is_beside_the_file_its_layout_writes(layout: Layout, page: str, copy: str) -> None:
    files = with_precompressed({page: PAGE}, {"gzip": BUILD_COMPRESSORS["gzip"]}, layout=layout)

    assert list(files) == [page, copy]


@pytest.mark.parametrize("path", ["/logo.png", "/logo.svgz", "/bundle.tar.gz", "/notes.unknownext", "/LICENSE"])
def test_a_file_whose_type_is_not_compressed_or_whose_bytes_are_already_encoded_gets_no_copy(path: str) -> None:
    assert with_precompressed({path: STYLE}) == {path: STYLE}


def test_a_coding_that_does_not_make_a_file_smaller_adds_no_copy() -> None:
    compressors = {"gzip": BUILD_COMPRESSORS["gzip"], "identity-ish": lambda content: content}

    assert list(with_precompressed({"/a.txt": b"x", "/b.txt": STYLE}, compressors)) == [
        "/a.txt",
        "/b.txt",
        "/b.txt.gz",
    ]


def test_a_coding_outside_the_sidecar_table_is_named_for_itself() -> None:
    files = with_precompressed({"/style.css": STYLE}, {"deflate": lambda content: content[:10]})

    assert files == {"/style.css": STYLE, "/style.css.deflate": STYLE[:10]}


def test_every_copy_comes_after_every_original() -> None:
    files = with_precompressed({"/a.css": STYLE, "/b.css": STYLE}, {"gzip": BUILD_COMPRESSORS["gzip"]})

    assert list(files) == ["/a.css", "/b.css", "/a.css.gz", "/b.css.gz"]


def test_gzip_copies_are_the_same_bytes_on_every_build() -> None:
    copy = with_precompressed({"/style.css": STYLE})["/style.css.gz"]

    assert copy[4:8] == b"\x00\x00\x00\x00"
    assert copy == gzip.compress(STYLE, compresslevel=9, mtime=0)


def test_a_copy_at_a_path_the_files_already_hold_is_refused() -> None:
    with pytest.raises(ValueError, match=f"^{re.escape('paths appear in more than one mapping: /style.css.gz')}$"):
        with_precompressed({"/style.css": STYLE, "/style.css.gz": b"hand-made"}, {"gzip": BUILD_COMPRESSORS["gzip"]})


def test_a_layout_that_would_write_a_copy_elsewhere_is_refused() -> None:
    def file_for(path: str) -> PurePosixPath:
        return PurePosixPath("assets", path.lstrip("/"))

    layout = Layout(file_for=file_for, url_for=DIRECTORY_INDEX.url_for)

    with pytest.raises(
        ValueError,
        match=f"^{re.escape("the layout does not write '/assets/style.css.gz' beside 'assets/style.css'")}",
    ):
        with_precompressed({"/style.css": STYLE}, {"gzip": BUILD_COMPRESSORS["gzip"]}, layout=layout)


def test_inventory_serves_the_copies_rather_than_compressing_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    files = with_precompressed({"/": PAGE, "/style.css": STYLE, "/logo.png": STYLE})
    write(files, tmp_path / "public")

    with caplog.at_level(logging.WARNING):
        served = inventory(tmp_path / "public", index="index.html")

    assert caplog.records == []
    assert sorted(served.assets) == ["index.html", "logo.png", "style.css"]
    for key, path in (("style.css", "/style.css"), ("index.html", "/index.html")):
        asset = served.assets[key]
        assert {coding: variant.body for coding, variant in asset.encodings.items()} == {
            b"br": files[f"{path}.br"],
            b"zstd": files[f"{path}.zst"],
            b"gzip": files[f"{path}.gz"],
        }
