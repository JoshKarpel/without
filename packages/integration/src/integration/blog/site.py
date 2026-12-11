"""
The blog as one function from its sources to its files, the shell around the parse and
build phases.

This is the file a site's author writes. It reads the sources, calls each phase in the
order its data needs, encodes each value by the call that suits it, and checks the
result. Nothing calls back into it: `write(site(...), directory)` builds the blog, and
a dev server would call the same function.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from without_html import DOCTYPE
from without_html import Element
from without_html import render
from without_site import check_links
from without_site import check_media_types
from without_site import disjoint
from without_site import hashed
from without_site import read_tree

from integration.blog.build import FEED_PATH
from integration.blog.build import build_feed
from integration.blog.build import build_index
from integration.blog.build import build_post
from integration.blog.build import build_tag_pages
from integration.blog.build import newest_first
from integration.blog.parse import parse_post
from integration.blog.parse import post_path

# The example blog's own sources: posts, a stylesheet, and static files.
CONTENT = Path(__file__).parent / "content"

# How many entries the feed carries; a reader polls it, so it holds the latest few.
FEED_LENGTH = 20


def html_document(page: Element) -> bytes:
    """A page tree encoded as the bytes of an HTML document."""
    return render([DOCTYPE, page]).encode()


def site(source: Path, base: str, *, per_page: int = 10) -> dict[str, bytes]:
    """
    Every file of the blog whose sources are in `source`, keyed by URL path.

    `source` holds `posts/*.md` (each named for its slug), `style.css`, and a `static`
    directory served as it is. `base` is the URL the site is served from, with no
    trailing slash, which only the feed needs, since a feed reader resolves nothing
    against the page. Raises `BrokenLinksError` for an internal link that does not
    resolve, and `ValueError` for a static file a browser could not be served.
    """
    posts = newest_first(parse_post(path.stem, path.read_text()) for path in sorted((source / "posts").glob("*.md")))
    style = hashed("/style.css", (source / "style.css").read_bytes())
    static = read_tree(source / "static")

    pages = disjoint(
        {post_path(post.slug): build_post(post, style.path) for post in posts},
        build_index(posts, per_page, style.path),
        build_tag_pages(posts, style.path),
    )
    feed = build_feed(posts[:FEED_LENGTH], base)

    files = disjoint(
        {path: html_document(page) for path, page in pages.items()},
        {FEED_PATH: ET.tostring(feed, encoding="utf-8", xml_declaration=True)},
        {style.path: style.content},
        static,
    )
    check_links(pages, known=files.keys())
    check_media_types(files)
    return files
