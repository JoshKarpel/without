from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from without_html import a
from without_html import p
from without_site import AtomEntry
from without_site import atom_feed

BASE = "https://example.com"
MONDAY = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
# A moment with no timezone, which names no instant.
NAIVE = datetime(2026, 3, 2, 9, 30, tzinfo=UTC).replace(tzinfo=None)
TUESDAY = datetime(2026, 3, 3, 17, 5, 1, tzinfo=timezone(timedelta(hours=-5)))


def encoded(feed: ET.Element) -> str:
    """The feed as the text of its document, as a reader receives it."""
    return ET.tostring(feed, encoding="unicode")


def test_a_feed_carries_its_own_parts_then_each_entry_in_order() -> None:
    entries = [
        AtomEntry(id=f"{BASE}/posts/b/", title="B & more", updated=TUESDAY, link=f"{BASE}/posts/b/"),
        AtomEntry(id=f"{BASE}/posts/a/", title="A", updated=MONDAY, link=f"{BASE}/posts/a/"),
    ]

    feed = atom_feed(
        entries,
        feed_id=f"{BASE}/",
        title="A blog",
        updated=TUESDAY,
        link=f"{BASE}/",
        self_link=f"{BASE}/feed.xml",
        subtitle="Notes",
        authors=["A. Author", "B. Author"],
    )

    assert encoded(feed) == (
        '<feed xmlns="http://www.w3.org/2005/Atom"><id>https://example.com/</id><title>A blog</title>'
        "<subtitle>Notes</subtitle><updated>2026-03-03T17:05:01-05:00</updated>"
        '<link href="https://example.com/" /><link href="https://example.com/feed.xml" rel="self" />'
        "<author><name>A. Author</name></author><author><name>B. Author</name></author>"
        "<entry><id>https://example.com/posts/b/</id><title>B &amp; more</title>"
        '<updated>2026-03-03T17:05:01-05:00</updated><link href="https://example.com/posts/b/" /></entry>'
        "<entry><id>https://example.com/posts/a/</id><title>A</title>"
        '<updated>2026-03-02T09:30:00+00:00</updated><link href="https://example.com/posts/a/" /></entry>'
        "</feed>"
    )


def test_an_entry_carries_its_optional_parts_and_its_body_as_escaped_html() -> None:
    entry = AtomEntry(
        id="tag:example.com,2026:a",
        title="A",
        updated=TUESDAY,
        published=MONDAY,
        summary="Short <and> plain",
        content=p(children=["See ", a(attrs={"href": f"{BASE}/b/"}, children="b")]),
        authors=("A. Author",),
    )

    feed = atom_feed([entry], feed_id=f"{BASE}/", title="A blog", updated=TUESDAY)

    assert encoded(feed) == (
        '<feed xmlns="http://www.w3.org/2005/Atom"><id>https://example.com/</id><title>A blog</title>'
        "<updated>2026-03-03T17:05:01-05:00</updated>"
        "<entry><id>tag:example.com,2026:a</id><title>A</title><updated>2026-03-03T17:05:01-05:00</updated>"
        "<published>2026-03-02T09:30:00+00:00</published><author><name>A. Author</name></author>"
        "<summary>Short &lt;and&gt; plain</summary>"
        '<content type="html">&lt;p&gt;See &lt;a href="https://example.com/b/"&gt;b&lt;/a&gt;&lt;/p&gt;</content>'
        "</entry></feed>"
    )


def test_an_entrys_html_body_reads_back_as_the_rendered_tree() -> None:
    entry = AtomEntry(id="urn:a", title="A", updated=MONDAY, content=p(children="x < y"), authors=("A",))

    feed = ET.fromstring(encoded(atom_feed([entry], feed_id="urn:feed", title="F", updated=MONDAY)))

    assert feed.findtext("{http://www.w3.org/2005/Atom}entry/{http://www.w3.org/2005/Atom}content") == "<p>x &lt; y</p>"


def test_a_feed_with_no_entries_is_still_a_feed() -> None:
    assert encoded(atom_feed([], feed_id="urn:feed", title="F", updated=MONDAY)) == (
        '<feed xmlns="http://www.w3.org/2005/Atom"><id>urn:feed</id><title>F</title>'
        "<updated>2026-03-02T09:30:00+00:00</updated></feed>"
    )


def test_every_entry_without_an_author_in_a_feed_without_one_is_named() -> None:
    entries = [
        AtomEntry(id="urn:a", title="A", updated=MONDAY, link=f"{BASE}/a/"),
        AtomEntry(id="urn:b", title="B", updated=MONDAY, link=f"{BASE}/b/", authors=("B",)),
        AtomEntry(id="urn:c", title="C", updated=MONDAY, link=f"{BASE}/c/"),
    ]

    with pytest.raises(ValueError, match=r"^entries with no author, in a feed with none: urn:a, urn:c$"):
        atom_feed(entries, feed_id="urn:feed", title="F", updated=MONDAY)


def test_entries_may_go_without_authors_when_the_feed_has_one() -> None:
    entry = AtomEntry(id="urn:a", title="A", updated=MONDAY, link=f"{BASE}/a/")

    assert "<author>" in encoded(atom_feed([entry], feed_id="urn:feed", title="F", updated=MONDAY, authors=["A"]))


def test_an_entry_with_neither_a_link_nor_content_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^an entry has a link, content, or both: 'urn:a'$"):
        AtomEntry(id="urn:a", title="A", updated=MONDAY, summary="only a summary")


@pytest.mark.parametrize("field", ["updated", "published"])
def test_an_entry_timestamp_without_a_timezone_is_refused(field: str) -> None:
    moments = {"updated": MONDAY, "published": MONDAY} | {field: NAIVE}

    with pytest.raises(ValueError, match=f"^{re.escape(f"a feed's timestamps have a timezone: {NAIVE!r}")}$"):
        AtomEntry(id="urn:a", title="A", link=f"{BASE}/a/", updated=moments["updated"], published=moments["published"])


def test_a_feed_updated_without_a_timezone_is_refused() -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(f"a feed's timestamps have a timezone: {NAIVE!r}")}$"):
        atom_feed([], feed_id="urn:feed", title="F", updated=NAIVE)
