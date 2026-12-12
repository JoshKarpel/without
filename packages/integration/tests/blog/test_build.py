from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date

from integration.blog import Post
from integration.blog.build import build_feed
from integration.blog.build import build_index
from integration.blog.build import build_post
from integration.blog.build import build_tag_pages
from integration.blog.build import newest_first
from integration.blog.build import published
from without_html import Element
from without_html import attribute
from without_html import elements_in
from without_html import p
from without_html import render
from without_html import text_of
from without_site import hashed

STYLE = hashed("/style.css", b"body { margin: 0 auto; }")
ATOM = "{http://www.w3.org/2005/Atom}"


def a_post(slug: str, published: date, tags: tuple[str, ...] = ("design",)) -> Post:
    return Post(slug=slug, title=f"Title of {slug}", published=published, tags=tags, body=(p(children=slug),))


FIRST = a_post("first", date(2026, 1, 2), ("meta",))
SECOND = a_post("second", date(2026, 2, 3), ("design", "html"))
THIRD = a_post("third", date(2026, 3, 4), ("design",))


def links_in(page: Element) -> list[tuple[str | None, str]]:
    """Every link in the page's `main`, as its `href` and its text."""
    main = next(element for element in elements_in(page) if element.tag == "main")
    return [(attribute(element, "href"), text_of(element)) for element in elements_in(main) if element.tag == "a"]


def test_posts_are_ordered_newest_first() -> None:
    assert newest_first([SECOND, FIRST, THIRD]) == (THIRD, SECOND, FIRST)


def test_a_date_reads_without_a_leading_zero() -> None:
    assert render(published(THIRD)) == '<time datetime="2026-03-04">March 4, 2026</time>'


def test_a_post_page_holds_its_title_date_tags_and_body_and_links_the_stylesheet() -> None:
    page = build_post(SECOND, STYLE)

    assert links_in(page) == [("/tags/design/", "design"), ("/tags/html/", "html")]
    assert text_of(page).endswith("Title of secondFebruary 3, 2026designhtmlsecond")
    assert [
        (attribute(element, "href"), attribute(element, "integrity"))
        for element in elements_in(page)
        if element.tag == "link"
    ] == [(STYLE.path, STYLE.integrity), ("/feed.xml", None)]


def test_a_post_page_is_built_once_per_post_and_stylesheet() -> None:
    assert build_post(FIRST, STYLE) is build_post(FIRST, STYLE)
    assert build_post(FIRST, STYLE) is not build_post(FIRST, hashed("/style.css", b"body { margin: 1rem; }"))


def test_the_index_is_paginated_with_links_between_neighbours() -> None:
    pages = build_index((THIRD, SECOND, FIRST), 2, STYLE)

    assert list(pages) == ["/", "/page/2/"]
    assert links_in(pages["/"]) == [
        ("/posts/third/", "Title of third"),
        ("/posts/second/", "Title of second"),
        ("/page/2/", "Older"),
    ]
    assert links_in(pages["/page/2/"]) == [("/posts/first/", "Title of first"), ("/", "Newer")]


def test_a_middle_index_page_links_both_ways() -> None:
    pages = build_index((THIRD, SECOND, FIRST), 1, STYLE)

    assert links_in(pages["/page/2/"]) == [("/posts/second/", "Title of second"), ("/", "Newer"), ("/page/3/", "Older")]


def test_a_blog_with_no_posts_still_has_a_home_page() -> None:
    pages = build_index((), 10, STYLE)

    assert list(pages) == ["/"]
    assert links_in(pages["/"]) == []


def test_each_tag_lists_its_posts_and_the_tag_index_lists_every_tag() -> None:
    pages = build_tag_pages((THIRD, SECOND, FIRST), STYLE)

    assert list(pages) == ["/tags/", "/tags/design/", "/tags/html/", "/tags/meta/"]
    assert links_in(pages["/tags/"]) == [("/tags/design/", "design"), ("/tags/html/", "html"), ("/tags/meta/", "meta")]
    assert links_in(pages["/tags/design/"]) == [
        ("/posts/third/", "Title of third"),
        ("/posts/second/", "Title of second"),
    ]


def test_the_feed_has_an_absolute_entry_per_post_and_is_updated_with_the_newest() -> None:
    feed = ET.fromstring(ET.tostring(build_feed((THIRD, FIRST), "https://blog.example")))

    assert feed.findtext(f"{ATOM}updated") == "2026-03-04T00:00:00+00:00"
    assert feed.find(f"{ATOM}link[@rel='self']").get("href") == "https://blog.example/feed.xml"  # type: ignore[union-attr]
    assert [
        (entry.findtext(f"{ATOM}id"), entry.findtext(f"{ATOM}title"), entry.findtext(f"{ATOM}updated"))
        for entry in feed.iter(f"{ATOM}entry")
    ] == [
        ("https://blog.example/posts/third/", "Title of third", "2026-03-04T00:00:00+00:00"),
        ("https://blog.example/posts/first/", "Title of first", "2026-01-02T00:00:00+00:00"),
    ]


def test_a_feed_with_no_posts_still_has_an_updated_time() -> None:
    feed = ET.fromstring(ET.tostring(build_feed((), "https://blog.example")))

    assert feed.findtext(f"{ATOM}updated") == "1970-01-01T00:00:00+00:00"
    assert list(feed.iter(f"{ATOM}entry")) == []
