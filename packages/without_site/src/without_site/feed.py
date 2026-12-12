"""
An Atom feed of a site's entries, a file built from what the script already holds.

Returned as an `xml.etree.ElementTree.Element` rather than bytes, like `sitemap`, so
the script encodes it where it encodes everything else. The feed's required parts
(RFC 4287) are arguments or fields without defaults, and the rules that span several
of them are checked when the feed is built, so a feed a reader would reject fails the
build instead.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from without_html import Node
from without_html import render

ATOM_NAMESPACE = "http://www.w3.org/2005/Atom"


@dataclass(frozen=True, slots=True)
class AtomEntry:
    """
    One entry in a feed: a post, a release, anything a reader is told about.

    `id` is a URI that names the entry for good, which a reader uses to tell a new entry
    from one it has shown, so it stays the same when the entry is edited or moves; its
    page's first absolute URL is the usual choice. `updated` is the last time it changed
    in a way the reader should see, and has a timezone. `link` is the absolute URL of its
    page.

    `content` is the entry's body as a tree, sent as HTML; a reader resolves its links
    against nothing in particular, so they are absolute. `summary` is plain text.
    An entry with neither `link` nor `content` says nothing a reader can show, so it is
    refused.
    """

    id: str
    title: str
    updated: datetime
    link: str | None = None
    published: datetime | None = None
    summary: str | None = None
    content: Node | None = None
    authors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.link is None and self.content is None:
            raise ValueError(f"an entry has a link, content, or both: {self.id!r}")
        timestamp(self.updated)
        if self.published is not None:
            timestamp(self.published)


def atom_feed(
    entries: Sequence[AtomEntry],
    *,
    feed_id: str,
    title: str,
    updated: datetime,
    link: str | None = None,
    self_link: str | None = None,
    subtitle: str | None = None,
    authors: Sequence[str] = (),
) -> ET.Element:
    """
    An Atom feed listing `entries` in the order given.

    ```python
    entries = [
        AtomEntry(id=f"{base}{post.path}", title=post.title, updated=post.updated, link=f"{base}{post.path}")
        for post in posts[:20]
    ]
    feed = atom_feed(
        entries,
        feed_id=f"{base}/",
        title="A blog",
        updated=max(entry.updated for entry in entries),
        link=f"{base}/",
        self_link=f"{base}/feed.xml",
        authors=["A. Author"],
    )
    files = disjoint(files, {"/feed.xml": ET.tostring(feed, encoding="utf-8", xml_declaration=True)})
    ```

    `feed_id` names the feed for good, as an entry's `id` does. `updated` is when the
    feed last changed, given rather than taken from the entries, since an edit that
    removes an entry changes the feed too. `link` is the absolute URL of the site the
    feed is about, and `self_link` the feed's own URL, which a reader that was handed a
    copy uses to find the original. `authors` are names.

    Raises `ValueError` when there are no feed `authors` and some entry has none
    either, since every entry needs one, inherited or its own, and for a timestamp
    without a timezone, which a reader could only guess at.
    """
    timestamp(updated)
    unattributed = [entry.id for entry in entries if not entry.authors]
    if not authors and unattributed:
        raise ValueError(f"entries with no author, in a feed with none: {', '.join(unattributed)}")
    feed = ET.Element("feed", xmlns=ATOM_NAMESPACE)
    ET.SubElement(feed, "id").text = feed_id
    ET.SubElement(feed, "title").text = title
    if subtitle is not None:
        ET.SubElement(feed, "subtitle").text = subtitle
    ET.SubElement(feed, "updated").text = timestamp(updated)
    if link is not None:
        ET.SubElement(feed, "link", href=link)
    if self_link is not None:
        ET.SubElement(feed, "link", href=self_link, rel="self")
    add_authors(feed, authors)
    for entry in entries:
        add_entry(feed, entry)
    return feed


def add_entry(feed: ET.Element, entry: AtomEntry) -> None:
    """Append `entry` to `feed`, building the element a feed is still being built into."""
    element = ET.SubElement(feed, "entry")
    ET.SubElement(element, "id").text = entry.id
    ET.SubElement(element, "title").text = entry.title
    ET.SubElement(element, "updated").text = timestamp(entry.updated)
    if entry.published is not None:
        ET.SubElement(element, "published").text = timestamp(entry.published)
    if entry.link is not None:
        ET.SubElement(element, "link", href=entry.link)
    add_authors(element, entry.authors)
    if entry.summary is not None:
        ET.SubElement(element, "summary").text = entry.summary
    if entry.content is not None:
        ET.SubElement(element, "content", type="html").text = render(entry.content)


def add_authors(parent: ET.Element, authors: Sequence[str]) -> None:
    """Append an `<author>` naming each of `authors` to `parent`."""
    for name in authors:
        ET.SubElement(ET.SubElement(parent, "author"), "name").text = name


def timestamp(moment: datetime) -> str:
    """
    `moment` as the RFC 3339 timestamp Atom requires, refusing one with no timezone,
    which names no instant.
    """
    if moment.utcoffset() is None:
        raise ValueError(f"a feed's timestamps have a timezone: {moment!r}")
    return moment.isoformat()
