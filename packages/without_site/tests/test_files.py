from __future__ import annotations

import re
from hashlib import sha256

import pytest
from without_site import FINGERPRINT_LENGTH
from without_site import check_media_types
from without_site import disjoint
from without_site import hashed


def test_disjoint_merges_mappings_with_distinct_paths() -> None:
    assert disjoint({"/a/": b"a"}, {"/b.css": b"b"}, {}) == {"/a/": b"a", "/b.css": b"b"}


def test_disjoint_names_every_path_that_repeats() -> None:
    with pytest.raises(ValueError, match=re.escape("more than one mapping: /a/, /c.png")):
        disjoint({"/a/": b"1", "/b/": b"2", "/c.png": b"3"}, {"/a/": b"4"}, {"/c.png": b"5", "/a/": b"6"})


def test_disjoint_merges_any_values() -> None:
    assert disjoint({"/a/": ("tree",)}, {"/b/": ("other",)}) == {"/a/": ("tree",), "/b/": ("other",)}


def test_disjoint_returns_a_new_mapping() -> None:
    first = {"/a/": b"a"}

    merged = disjoint(first)
    merged["/b/"] = b"b"

    assert first == {"/a/": b"a"}


def test_a_hashed_path_carries_a_fingerprint_before_its_suffix() -> None:
    fingerprint = sha256(b"body { color: red }").hexdigest()[:FINGERPRINT_LENGTH]

    assert hashed("/css/style.css", b"body { color: red }").path == f"/css/style.{fingerprint}.css"


@pytest.mark.parametrize(
    ("path", "pattern"),
    [("/app.min.js", r"/app\.min\.[0-9a-f]{12}\.js"), ("/LICENSE", r"/LICENSE\.[0-9a-f]{12}")],
)
def test_the_fingerprint_goes_before_the_last_suffix_only(path: str, pattern: str) -> None:
    assert re.fullmatch(pattern, hashed(path, b"x").path)


def test_a_hashed_file_keeps_its_bytes() -> None:
    assert hashed("/a.css", b"a { }").content == b"a { }"


def test_the_fingerprint_changes_with_the_bytes() -> None:
    assert hashed("/a.css", b"a { }").path != hashed("/a.css", b"b { }").path


def test_a_page_is_not_fingerprinted() -> None:
    with pytest.raises(ValueError, match="page"):
        hashed("/posts/", b"<p>")


@pytest.mark.security("a fingerprinted path is written as a file, so it is held to a site path's rules")
def test_a_hashed_path_that_could_escape_is_refused() -> None:
    with pytest.raises(ValueError, match="site path"):
        hashed("/../style.css", b"")


def test_paths_whose_extensions_name_media_types_pass() -> None:
    check_media_types(["/", "/posts/a/", "/style.css", "/logo.svgz", "/feed.xml", "/robots.txt"])


def test_every_path_with_no_media_type_is_named() -> None:
    with pytest.raises(ValueError, match=re.escape("extensions: /CNAME, /notes.unknownextension")):
        check_media_types(["/style.css", "/CNAME", "/notes.unknownextension"])
