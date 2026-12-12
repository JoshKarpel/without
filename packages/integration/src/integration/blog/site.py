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
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from without_html import DOCTYPE
from without_html import Element
from without_html import render
from without_site import BUILD_COMPRESSORS
from without_site import Compress
from without_site import Hashed
from without_site import HeaderRule
from without_site import Redirect
from without_site import check_links
from without_site import check_media_types
from without_site import check_reachable
from without_site import disjoint
from without_site import hashed
from without_site import headers_file
from without_site import immutable_rules
from without_site import read_tree
from without_site import redirects_file
from without_site import sitemap
from without_site import with_precompressed

from integration.blog.build import FEED_PATH
from integration.blog.build import build_feed
from integration.blog.build import build_index
from integration.blog.build import build_post
from integration.blog.build import build_tag_pages
from integration.blog.build import newest_first
from integration.blog.parse import Post
from integration.blog.parse import parse_post
from integration.blog.parse import post_path

# The example blog's own sources: posts, a stylesheet, and static files.
CONTENT = Path(__file__).parent / "content"

# How many entries the feed carries; a reader polls it, so it holds the latest few.
FEED_LENGTH = 20

SITEMAP_PATH = "/sitemap.xml"

# The paths something other than the blog's own links asks for: the home page, and the
# files feed readers and crawlers fetch by name. Every other file has to be linked from
# one of these, page by page.
ROOTS = ("/", FEED_PATH, SITEMAP_PATH, "/robots.txt")

# URLs the blog answers with a redirect rather than a page: a reader who trims a post's
# URL back to `/posts/` lands on the newest posts.
REDIRECTS = (Redirect("/posts/", "/"),)

# Headers every response carries, besides the cache policy for fingerprinted files.
EVERY_RESPONSE = HeaderRule("/*", {"Referrer-Policy": "strict-origin-when-cross-origin"})

# The build compressors, each cached on the bytes it is given, so a rebuild in the same
# process compresses only files whose bytes changed. Compressing at build levels is
# most of a cold build (see `just bench-site`), and a page whose post did not change
# renders to the same bytes, so this is what makes a rebuild cheap. The bound has to
# exceed the files one build compresses, for the same reason `build_post`'s does.
COMPRESSORS: Mapping[str, Compress] = frozendict(
    (coding, lru_cache(maxsize=16_384)(compress)) for coding, compress in BUILD_COMPRESSORS.items()
)


@dataclass(frozen=True, slots=True)
class Sources:
    """The blog's inputs, parsed: its posts newest first, its stylesheet, and its static files."""

    posts: tuple[Post, ...]
    style: Hashed
    static: dict[str, bytes]


@dataclass(frozen=True, slots=True)
class Built:
    """The blog's rich values, before encoding: its pages as trees, and its feed and sitemap as XML."""

    pages: dict[str, Element]
    feed: ET.Element
    sitemap: ET.Element


def site(source: Path, base: str, *, per_page: int = 10) -> dict[str, bytes]:
    """
    Every file of the blog whose sources are in `source`, keyed by URL path.

    `source` holds `posts/*.md` (each named for its slug), `style.css`, and a `static`
    directory served as it is. `base` is the URL the site is served from, with no
    trailing slash, which the feed and the sitemap need, since what reads them resolves
    nothing against a page. Raises `BrokenLinksError` for an internal link that does not
    resolve, and `ValueError` for a static file a browser could not be served or a file
    no link reaches.

    Each phase is a function of its own, so the benchmark can time them apart; this is
    the order they run in, and each takes only what the ones before it returned.
    """
    sources = parse_sources(source)
    built = build_site(sources, base, per_page)
    files = encode_site(sources, built)
    check_site(built, files)
    return precompress(with_host_files(sources, files))


def parse_sources(source: Path) -> Sources:
    """Parse: read every source under `source` into typed values."""
    posts = (parse_post(path.stem, path.read_text()) for path in sorted((source / "posts").glob("*.md")))
    return Sources(
        posts=newest_first(posts),
        style=hashed("/style.css", (source / "style.css").read_bytes()),
        static=read_tree(source / "static"),
    )


def build_site(sources: Sources, base: str, per_page: int) -> Built:
    """Build: the parsed posts into page trees, an Atom feed, and a sitemap."""
    style = sources.style
    pages = disjoint(
        {post_path(post.slug): build_post(post, style) for post in sources.posts},
        build_index(sources.posts, per_page, style),
        build_tag_pages(sources.posts, style),
    )
    return Built(pages=pages, feed=build_feed(sources.posts[:FEED_LENGTH], base), sitemap=sitemap(pages, base))


def encode_site(sources: Sources, built: Built) -> dict[str, bytes]:
    """Encode: each built value into bytes by the call that suits it, merged with the files served as they are."""
    return disjoint(
        {path: html_document(page) for path, page in built.pages.items()},
        {FEED_PATH: xml_document(built.feed), SITEMAP_PATH: xml_document(built.sitemap)},
        {sources.style.path: sources.style.content},
        sources.static,
    )


def check_site(built: Built, files: dict[str, bytes]) -> None:
    """
    Check the whole site once every path is known: its internal links and redirects,
    that every file can be served, and that every file is linked from somewhere.
    """
    check_links(built.pages, known=files.keys(), redirects=REDIRECTS)
    check_media_types(files)
    check_reachable(built.pages, files, roots=ROOTS, redirects=REDIRECTS)


def with_host_files(sources: Sources, files: dict[str, bytes]) -> dict[str, bytes]:
    """
    `files` with the two the host reads rather than serves: `_headers`, which caches the
    fingerprinted stylesheet forever, and `_redirects`.

    Added after the checks, since they are configuration rather than files a browser
    fetches or a page links to.
    """
    rules = [*immutable_rules([sources.style.path], files), EVERY_RESPONSE]
    return disjoint(files, {"/_headers": headers_file(rules, files), "/_redirects": redirects_file(REDIRECTS)})


def precompress(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """`files` with the precompressed copies a host serves, made by the cached `COMPRESSORS`."""
    return with_precompressed(files, COMPRESSORS)


def html_document(page: Element) -> bytes:
    """A page tree encoded as the bytes of an HTML document."""
    return render([DOCTYPE, page]).encode()


def xml_document(root: ET.Element) -> bytes:
    """An XML tree encoded as the bytes of a UTF-8 document with its declaration."""
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
