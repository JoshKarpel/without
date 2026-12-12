from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest
from without_site import HTML_SUFFIX
from without_site import MAX_SITEMAP_URLS
from without_site import sitemap
from without_site import sitemap_urls

BASE = "https://example.com"
LOC = "{http://www.sitemaps.org/schemas/sitemap/0.9}url/{http://www.sitemaps.org/schemas/sitemap/0.9}loc"


def locations(urlset: ET.Element) -> list[str | None]:
    """Each `<loc>` in a sitemap, read back from its encoded bytes as a crawler would."""
    return [loc.text for loc in ET.fromstring(ET.tostring(urlset)).findall(LOC)]


def test_every_page_is_listed_at_its_absolute_url_in_order() -> None:
    urls = sitemap(["/", "/posts/b/", "/style.css", "/posts/a/", "/feed.xml"], "https://example.com")

    assert locations(urls) == ["https://example.com/", "https://example.com/posts/b/", "https://example.com/posts/a/"]


def test_a_page_is_listed_at_the_url_its_layout_serves() -> None:
    urls = sitemap(["/", "/posts/a/"], "https://example.com", layout=HTML_SUFFIX)

    assert locations(urls) == ["https://example.com/", "https://example.com/posts/a"]


def test_a_decoded_path_is_listed_percent_encoded() -> None:
    urls = sitemap(["/posts/café & cake/"], "https://example.com")

    assert locations(urls) == ["https://example.com/posts/caf%C3%A9%20%26%20cake/"]


def test_the_document_is_a_urlset_in_the_sitemap_namespace() -> None:
    assert ET.tostring(sitemap(["/"], "https://example.com")) == (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.com/</loc></url></urlset>'
    )


def test_a_base_with_a_trailing_slash_is_refused() -> None:
    with pytest.raises(
        ValueError, match=f"^{re.escape("a sitemap's base has no trailing slash: 'https://example.com/'")}$"
    ):
        sitemap(["/"], "https://example.com/")


def test_a_base_with_a_trailing_slash_is_refused_when_reading_back() -> None:
    document = ET.tostring(sitemap(["/"], BASE), encoding="utf-8")

    with pytest.raises(ValueError, match=f"^{re.escape(f"a sitemap's base has no trailing slash: '{BASE}/'")}$"):
        sitemap_urls(document, f"{BASE}/")


def test_a_page_path_that_could_not_be_written_is_refused() -> None:
    with pytest.raises(ValueError, match="no empty"):
        sitemap(["/a//"], "https://example.com")


def test_as_many_pages_as_one_sitemap_allows_are_listed() -> None:
    pages = [f"/{number}/" for number in range(MAX_SITEMAP_URLS + 1)]

    assert len(locations(sitemap(pages[:-1], "https://example.com"))) == MAX_SITEMAP_URLS
    with pytest.raises(ValueError, match=f"^{MAX_SITEMAP_URLS + 1} pages is more than the {MAX_SITEMAP_URLS} one"):
        sitemap(pages, "https://example.com")


def test_the_urls_a_sitemap_lists_are_read_back_as_the_paths_it_was_given() -> None:
    document = ET.tostring(sitemap(["/", "/posts/café/", "/posts/a b/"], BASE), encoding="utf-8")

    assert sitemap_urls(document, BASE) == ("/", "/posts/café/", "/posts/a b/")


def test_a_document_that_is_not_a_sitemap_is_refused() -> None:
    with pytest.raises(
        ValueError,
        match=r"^not a sitemap: its root element is '\{http://www.sitemaps.org/schemas/sitemap/0.9\}sitemapindex'$",
    ):
        sitemap_urls(b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>', BASE)


def test_a_urlset_outside_the_namespace_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^not a sitemap: its root element is 'urlset'$"):
        sitemap_urls(b"<urlset><url><loc>https://example.com/</loc></url></urlset>", BASE)


def test_every_url_outside_the_base_is_named() -> None:
    document = (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://example.com/</loc></url>"
        b"<url><loc>https://other.example/a/</loc></url>"
        b"<url><loc>https://example.community/</loc></url>"
        b"<url><loc></loc></url>"
        b"</urlset>"
    )

    with pytest.raises(
        ValueError,
        match=r"^sitemap URLs outside https://example\.com: https://other\.example/a/, https://example\.community/, $",
    ):
        sitemap_urls(document, BASE)
