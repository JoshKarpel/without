from __future__ import annotations

import mimetypes
import re
from hashlib import sha256

import pytest
from without_site import FINGERPRINT_LENGTH
from without_site import Diff
from without_site import check_media_types
from without_site import diff
from without_site import disjoint
from without_site import hashed


def test_disjoint_merges_mappings_with_distinct_paths() -> None:
    assert disjoint({"/a/": b"a"}, {"/b.css": b"b"}, {}) == {"/a/": b"a", "/b.css": b"b"}


def test_disjoint_names_every_path_that_repeats() -> None:
    with pytest.raises(ValueError, match=re.escape("more than one mapping: /a/, /c.png")):
        disjoint({"/a/": b"1", "/b/": b"2", "/c.png": b"3"}, {"/a/": b"4"}, {"/c.png": b"5", "/a/": b"6"})


def test_disjoint_names_a_path_once_however_often_it_repeats() -> None:
    with pytest.raises(ValueError, match=re.escape("more than one mapping: /a/") + "$"):
        disjoint({"/a/": b"1"}, {"/a/": b"2"}, {"/a/": b"3"})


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
    ("path", "fingerprinted"),
    [
        ("/app.min.js", "/app.min.{}.js"),
        ("/vendor/jquery-3.7.1.min.js", "/vendor/jquery-3.7.1.min.{}.js"),
        ("/bundle.tar.gz", "/bundle.{}.tar.gz"),
        ("/data.json.br", "/data.{}.json.br"),
        ("/logo.svgz", "/logo.{}.svgz"),
        ("/archive.gz", "/archive.{}.gz"),
        ("/LICENSE", "/LICENSE.{}"),
        ("/.well-known/security.txt", "/.well-known/security.{}.txt"),
        ("/.htaccess", "/.htaccess.{}"),
        ("/v1.2/LICENSE", "/v1.2/LICENSE.{}"),
        ("/a.b.tar.gz", "/a.b.{}.tar.gz"),
        ("/.json.gz", "/.json.{}.gz"),
    ],
)
def test_the_fingerprint_goes_before_the_suffixes_naming_the_type_and_coding(path: str, fingerprinted: str) -> None:
    fingerprint = sha256(b"x").hexdigest()[:FINGERPRINT_LENGTH]

    assert hashed(path, b"x").path == fingerprinted.format(fingerprint)


@pytest.mark.parametrize("path", ["/bundle.tar.gz", "/data.json.br", "/logo.svgz", "/vendor/jquery-3.7.1.min.js"])
def test_a_fingerprinted_file_is_served_as_its_original_would_be(path: str) -> None:
    assert mimetypes.guess_file_type(hashed(path, b"x").path) == mimetypes.guess_file_type(path)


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


def test_integrity_is_the_sha384_of_the_bytes_in_base64() -> None:
    # The value the subresource integrity spec's own example gives for `alert('Hello, world.');`.
    style = hashed("/app.js", b"alert('Hello, world.');")

    assert style.integrity == "sha384-H8BRh8j48O9oYatfu5AZzq6A9RINhZO5H16dQZngK7T62em8MUt1FLm52t+eX6xO"


def test_a_diff_names_what_was_added_removed_and_changed() -> None:
    previous = {"/": b"home", "/a/": b"a", "/style.css": b"old", "/gone.png": b"png"}
    current = {"/": b"home", "/a/": b"a, edited", "/style.css": b"new", "/b/": b"b"}

    assert diff(previous, current) == Diff(
        added=frozenset({"/b/"}), removed=frozenset({"/gone.png"}), changed=frozenset({"/a/", "/style.css"})
    )


def test_bytes_made_anew_with_the_same_value_are_unchanged() -> None:
    assert diff({"/": b"".join([b"ho", b"me"])}, {"/": b"home"}) == Diff(frozenset(), frozenset(), frozenset())
