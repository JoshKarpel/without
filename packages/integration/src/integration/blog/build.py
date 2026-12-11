"""
The blog's build phase: parsed posts into rich values, page trees and an Atom feed.

Every function here is pure and takes what it reads as arguments, the stylesheet's
fingerprinted URL included, so each can be cached or called on its own. Nothing here
encodes: a page stays a tree until the site function renders it, so the link check can
read it first.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable
from collections.abc import Sequence
from datetime import date
from functools import lru_cache
from itertools import batched

from without_html import Element
from without_html import Node
from without_html import a
from without_html import article
from without_html import body
from without_html import h1
from without_html import head
from without_html import header
from without_html import html
from without_html import li
from without_html import link
from without_html import main
from without_html import meta
from without_html import nav
from without_html import time
from without_html import title
from without_html import ul

from integration.blog.parse import Post
from integration.blog.parse import post_path

BLOG_TITLE = "An example blog"
AUTHOR = "An example author"
FEED_PATH = "/feed.xml"
TAGS_PATH = "/tags/"
ATOM = "http://www.w3.org/2005/Atom"

# The feed's `updated` when there are no posts to take it from, since Atom requires one.
NO_POSTS_YET = date(1970, 1, 1)


def newest_first(posts: Iterable[Post]) -> tuple[Post, ...]:
    """`posts` by publication date, newest first, the order every listing shows them in."""
    return tuple(sorted(posts, key=lambda post: post.published, reverse=True))


def tag_path(tag: str) -> str:
    """The URL path of the page listing every post with `tag`."""
    return f"{TAGS_PATH}{tag}/"


def index_path(number: int) -> str:
    """The URL path of the index page counting from zero: `/` first, then `/page/2/`."""
    return "/" if number == 0 else f"/page/{number + 1}/"


def page(heading: str, content: Node, style: str) -> Element:
    """
    The frame every page shares: the head, the site's navigation, and `content` as the
    page's main element.

    `style` is the stylesheet's fingerprinted URL, passed in rather than looked up, so
    the page links to exactly the file the site writes.
    """
    return html(
        attrs={"lang": "en"},
        children=[
            head(
                children=[
                    meta(attrs={"charset": "utf-8"}),
                    title(children=f"{heading} | {BLOG_TITLE}"),
                    link(attrs={"rel": "stylesheet", "href": style}),
                    link(attrs={"rel": "alternate", "type": "application/atom+xml", "href": FEED_PATH}),
                ]
            ),
            body(
                children=[
                    header(
                        children=nav(
                            children=[
                                a(attrs={"href": "/"}, children=BLOG_TITLE),
                                a(attrs={"href": TAGS_PATH}, children="Tags"),
                            ]
                        )
                    ),
                    main(children=content),
                ]
            ),
        ],
    )


def published(post: Post) -> Element:
    """When `post` was published, readable and machine-readable."""
    day = post.published
    return time(attrs={"datetime": day.isoformat()}, children=f"{day:%B} {day.day}, {day.year}")


def tag_list(tags: Sequence[str]) -> Element:
    """Links to the page for each of `tags`."""
    return ul(cls="tags", children=[li(children=a(attrs={"href": tag_path(tag)}, children=tag)) for tag in tags])


def post_list(posts: Sequence[Post]) -> Element:
    """A link to each of `posts`, with its date."""
    return ul(
        children=[
            li(children=[a(attrs={"href": post_path(post.slug)}, children=post.title), " ", published(post)])
            for post in posts
        ]
    )


@lru_cache(maxsize=4096)
def build_post(post: Post, style: str) -> Element:
    """
    The page for one post.

    Cached on the post and the stylesheet's URL, which is everything it reads, so a
    rebuild in the same process returns the page for an unchanged post without building
    it again. The bound has to exceed the number of posts, since a rebuild asks for each
    in the same order and a smaller cache would evict every entry just before it is
    needed.
    """
    return page(
        post.title,
        article(children=[h1(children=post.title), published(post), tag_list(post.tags), *post.body]),
        style,
    )


def build_index(posts: Sequence[Post], per_page: int, style: str) -> dict[str, Element]:
    """
    The index, `per_page` posts at a time, keyed by each page's path.

    `posts` is in the order the pages list them. There is always a first page, so a
    blog with no posts still has a home page; each page links to its neighbours.
    """
    chunks = tuple(batched(posts, per_page, strict=False)) or ((),)
    return {index_path(number): build_index_page(chunks, number, style) for number in range(len(chunks))}


def build_index_page(chunks: Sequence[Sequence[Post]], number: int, style: str) -> Element:
    """Index page `number`, counting from zero, of the pages `chunks` lists."""
    neighbours = [
        *([a(attrs={"href": index_path(number - 1), "rel": "prev"}, children="Newer")] if number > 0 else []),
        *(
            [a(attrs={"href": index_path(number + 1), "rel": "next"}, children="Older")]
            if number + 1 < len(chunks)
            else []
        ),
    ]
    heading = BLOG_TITLE if number == 0 else f"{BLOG_TITLE}, page {number + 1}"
    return page(heading, [h1(children=heading), post_list(chunks[number]), nav(children=neighbours)], style)


def build_tag_pages(posts: Sequence[Post], style: str) -> dict[str, Element]:
    """A page per tag listing its posts, and a page listing every tag, keyed by path."""
    tags = sorted({tag for post in posts for tag in post.tags})
    tagged = {tag: [post for post in posts if tag in post.tags] for tag in tags}
    return {
        TAGS_PATH: page("Tags", [h1(children="Tags"), tag_list(tags)], style),
        **{
            tag_path(tag): page(f"Tagged {tag}", [h1(children=f"Tagged {tag}"), post_list(found)], style)
            for tag, found in tagged.items()
        },
    }


def build_feed(posts: Sequence[Post], base: str) -> ET.Element:
    """
    An Atom feed of `posts`, whose links are absolute URLs under `base`.

    A feed is XML rather than HTML, which `without-html` does not write (it refuses a
    `link` element with children), so it is an `ElementTree` element, encoded by
    `ElementTree.tostring` where the site is encoded.
    """
    feed = ET.Element("feed", xmlns=ATOM)
    ET.SubElement(feed, "title").text = BLOG_TITLE
    ET.SubElement(feed, "id").text = f"{base}/"
    ET.SubElement(feed, "link", href=f"{base}{FEED_PATH}", rel="self")
    ET.SubElement(feed, "link", href=f"{base}/")
    ET.SubElement(feed, "updated").text = atom_date(max((post.published for post in posts), default=NO_POSTS_YET))
    ET.SubElement(ET.SubElement(feed, "author"), "name").text = AUTHOR
    for post in posts:
        entry = ET.SubElement(feed, "entry")
        ET.SubElement(entry, "title").text = post.title
        ET.SubElement(entry, "id").text = f"{base}{post_path(post.slug)}"
        ET.SubElement(entry, "link", href=f"{base}{post_path(post.slug)}")
        ET.SubElement(entry, "updated").text = atom_date(post.published)
    return feed


def atom_date(day: date) -> str:
    """`day` as the timestamp Atom requires, at midnight UTC."""
    return f"{day.isoformat()}T00:00:00Z"
