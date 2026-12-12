from __future__ import annotations

import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from integration.blog import CONTENT
from integration.blog import site
from without_site import BrokenLink
from without_site import BrokenLinksError
from without_site import hashed
from without_site import write

BASE = "https://blog.example"


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A copy of the example blog's sources that a test can add to."""
    return Path(shutil.copytree(CONTENT, tmp_path / "content"))


SIDECARS = (".br", ".zst", ".gz")


def test_the_example_blog_is_every_page_its_posts_make_and_its_files() -> None:
    style = hashed("/style.css", (CONTENT / "style.css").read_bytes())
    files = site(CONTENT, BASE, per_page=2)

    assert sorted(path for path in files if not path.endswith(SIDECARS)) == sorted(
        [
            "/",
            "/page/2/",
            "/posts/hello/",
            "/posts/links/",
            "/posts/markdown/",
            "/posts/trees/",
            "/tags/",
            "/tags/design/",
            "/tags/html/",
            "/tags/markdown/",
            "/tags/meta/",
            "/feed.xml",
            "/sitemap.xml",
            style.path,
            "/images/pipeline.svg",
            "/robots.txt",
            "/_headers",
            "/_redirects",
        ]
    )


def test_each_compressible_file_has_its_precompressed_copies_beside_the_file_it_is_written_as() -> None:
    style = hashed("/style.css", (CONTENT / "style.css").read_bytes())
    files = site(CONTENT, BASE)

    for written in ("/posts/trees/index.html", "/feed.xml", style.path, "/images/pipeline.svg"):
        assert [f"{written}{suffix}" in files for suffix in SIDECARS] == [True, True, True], written


def test_the_sitemap_lists_every_page_at_its_absolute_url() -> None:
    urlset = ET.fromstring(site(CONTENT, BASE, per_page=2)["/sitemap.xml"])

    assert sorted(loc.text or "" for loc in urlset.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")) == [
        f"{BASE}{path}"
        for path in sorted(
            [
                "/",
                "/page/2/",
                "/posts/hello/",
                "/posts/links/",
                "/posts/markdown/",
                "/posts/trees/",
                "/tags/",
                "/tags/design/",
                "/tags/html/",
                "/tags/markdown/",
                "/tags/meta/",
            ]
        )
    ]


def test_pages_link_the_fingerprinted_stylesheet() -> None:
    style = hashed("/style.css", (CONTENT / "style.css").read_bytes())
    files = site(CONTENT, BASE)

    assert files[style.path] == style.content
    assert (
        f'<link rel="stylesheet" href="{style.path}" integrity="{style.integrity}">'.encode() in files["/posts/hello/"]
    )


def test_static_files_are_served_as_they_are() -> None:
    assert site(CONTENT, BASE)["/robots.txt"] == (CONTENT / "static" / "robots.txt").read_bytes()


def test_the_feed_is_an_encoded_xml_document() -> None:
    assert site(CONTENT, BASE)["/feed.xml"].startswith(b"<?xml version='1.0' encoding='utf-8'?>\n<feed")


def test_the_example_blog_writes_as_a_directory_index(tmp_path: Path) -> None:
    write(site(CONTENT, BASE), tmp_path / "public")

    assert (tmp_path / "public" / "posts" / "trees" / "index.html").read_bytes().startswith(b"<!doctype html>")
    assert (tmp_path / "public" / "images" / "pipeline.svg").is_file()


def test_a_post_link_to_a_missing_post_fails_the_build(source: Path) -> None:
    (source / "posts" / "dangling.md").write_text(
        '---\ntitle = "Dangling"\npublished = 2026-06-01\ntags = ["meta"]\n---\n\nSee [this](post:nowhere).\n'
    )

    with pytest.raises(BrokenLinksError) as caught:
        site(source, BASE)

    assert caught.value.links == (BrokenLink("/posts/dangling/", "href", "/posts/nowhere/", "no such path"),)


def test_a_post_link_to_a_missing_heading_fails_the_build(source: Path) -> None:
    (source / "posts" / "dangling.md").write_text(
        '---\ntitle = "Dangling"\npublished = 2026-06-01\ntags = ["meta"]\n---\n\nSee [this](post:trees#nowhere).\n'
    )

    with pytest.raises(BrokenLinksError) as caught:
        site(source, BASE)

    assert caught.value.links == (
        BrokenLink(
            "/posts/dangling/", "href", "/posts/trees/#nowhere", "no element with id 'nowhere' on /posts/trees/"
        ),
    )


def test_a_static_file_at_a_built_path_fails_the_build(source: Path) -> None:
    (source / "static" / "feed.xml").write_bytes(b"<feed/>")

    with pytest.raises(ValueError, match=f"^{re.escape('paths appear in more than one mapping: /feed.xml')}$"):
        site(source, BASE)


def test_a_static_file_no_browser_could_be_served_fails_the_build(source: Path) -> None:
    (source / "static" / "notes.unknownext").write_bytes(b"")

    with pytest.raises(
        ValueError, match=f"^{re.escape("no media type for these paths' extensions: /notes.unknownext")}$"
    ):
        site(source, BASE)


def test_the_host_caches_the_fingerprinted_stylesheet_forever() -> None:
    style = hashed("/style.css", (CONTENT / "style.css").read_bytes())

    assert (
        site(CONTENT, BASE)["/_headers"]
        == (
            f"{style.path}\n  Cache-Control: public, max-age=31536000, immutable\n"
            "/*\n  Referrer-Policy: strict-origin-when-cross-origin\n"
        ).encode()
    )


def test_the_host_redirects_the_posts_directory_to_the_newest_posts() -> None:
    assert site(CONTENT, BASE)["/_redirects"] == b"/posts/ / 301\n"


def test_an_image_no_page_links_to_fails_the_build(source: Path) -> None:
    (source / "static" / "images" / "unused.svg").write_text("<svg/>")

    with pytest.raises(ValueError, match=r"^paths no link reaches from the roots: /images/unused\.svg$"):
        site(source, BASE)
