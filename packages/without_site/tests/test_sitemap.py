from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest
from without_site import HTML_SUFFIX
from without_site import MAX_SITEMAP_URLS
from without_site import sitemap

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


def test_a_page_path_that_could_not_be_written_is_refused() -> None:
    with pytest.raises(ValueError, match="no empty"):
        sitemap(["/a//"], "https://example.com")


def test_as_many_pages_as_one_sitemap_allows_are_listed() -> None:
    pages = [f"/{number}/" for number in range(MAX_SITEMAP_URLS + 1)]

    assert len(locations(sitemap(pages[:-1], "https://example.com"))) == MAX_SITEMAP_URLS
    with pytest.raises(ValueError, match=f"^{MAX_SITEMAP_URLS + 1} pages is more than the {MAX_SITEMAP_URLS} one"):
        sitemap(pages, "https://example.com")
