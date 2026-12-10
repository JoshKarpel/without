"""
Checking a site's internal links, over its pages as trees, once every path is known.

The one place this package reads a whole site rather than one file: whether a link
resolves depends on every other page, so it runs after the build, over the trees the
script still holds, reading them through `without_html`'s readers.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import unquote
from urllib.parse import urljoin
from urllib.parse import urlsplit

from without_html import AnyElement
from without_html import Node
from without_html import attribute
from without_html import elements_in

from without_site.paths import DIRECTORY_INDEX
from without_site.paths import Layout

# The attributes that name a URL a browser follows or fetches, by element. `srcset`
# holds several URLs, so it is read by `srcset_urls`; the rest hold one. Attributes that
# name a URL nobody fetches (`cite` on a blockquote) are left out, since a stale one
# breaks nothing a reader sees.
LINKING_ATTRIBUTES: Mapping[str, tuple[str, ...]] = {
    "a": ("href",),
    "area": ("href",),
    "link": ("href",),
    "img": ("src", "srcset"),
    "source": ("src", "srcset"),
    "script": ("src",),
    "iframe": ("src",),
    "embed": ("src",),
    "audio": ("src",),
    "video": ("src", "poster"),
    "track": ("src",),
    "input": ("src",),
    "object": ("data",),
}

# The fragment a browser resolves with no element to match: `#top` scrolls to the top of
# the page, by the HTML standard's rule for indicated parts of a document, matched
# case-insensitively. A bare `#` does too, and never reaches the comparison.
TOP_OF_PAGE = "top"


@dataclass(frozen=True, slots=True)
class BrokenLink:
    """One internal link that does not resolve: where it is, what it says, and why."""

    page: str
    attribute: str
    url: str
    reason: str


class BrokenLinksError(ValueError):
    """
    Raised by `check_links`, naming every internal link that does not resolve.

    The links are on `links` as values, so a dev server or an editor integration can show
    them without parsing the message.
    """

    def __init__(self, links: tuple[BrokenLink, ...]) -> None:
        self.links = links
        lines = (f"{link.page}: {link.attribute}={link.url!r} ({link.reason})" for link in links)
        super().__init__("internal links that do not resolve:\n" + "\n".join(lines))

    def __reduce__(self) -> tuple[type[BrokenLinksError], tuple[tuple[BrokenLink, ...]]]:
        """
        Rebuild from `links` rather than from the message.

        An exception is pickled as its class called on `args`, which here is the message,
        so without this one raised in a worker process cannot cross back to its parent.
        """
        return (BrokenLinksError, (self.links,))


def check_links(pages: Mapping[str, Node], known: Iterable[str], *, layout: Layout = DIRECTORY_INDEX) -> None:
    """
    Raise `BrokenLinksError` naming every internal link in `pages` that does not resolve.

    ```python
    check_links(pages, known=files.keys())
    check_links(pages, known=files.keys(), layout=HTML_SUFFIX)  # the layout `write` used
    ```

    `pages` maps each page's path to its tree; `known` is every path the site writes,
    pages included, so a link to an asset that was never added to the files fails
    here rather than in a browser. A link has to use the URL `layout` serves its target
    at: under `HTML_SUFFIX`, the page `/posts/a/` is linked as `/posts/a`.

    A link is internal when it names no scheme and no host. A relative one resolves
    against the URL its page is served at, its query is ignored, and it is
    percent-decoded before the lookup, since a site's keys are decoded paths. A
    `#fragment` on a link to a page in `pages` must match an element's `id` (or an
    `<a name>`) there; a fragment on a link to any other file is not checked. A page's
    `<base href>` is not read, so relative links on a page that has one are resolved
    against the page itself.

    Links inside `Markup` are not read, since the tree holds a string there rather than
    elements: raw HTML passed through from markdown is the author's to check.
    """
    served = {layout.url_for(path): path for path in known}
    anchors: dict[str, frozenset[str]] = {}
    broken: list[BrokenLink] = []
    for page, tree in pages.items():
        for element in elements_in(tree):
            for name, url in urls_of(element):
                reason = unresolved(layout.url_for(page), url, served, pages, anchors)
                if reason is not None:
                    broken.append(BrokenLink(page, name, url, reason))
    if broken:
        raise BrokenLinksError(tuple(broken))


def urls_of(element: AnyElement) -> Iterator[tuple[str, str]]:
    """Each URL `element` links to or fetches, with the attribute that names it."""
    for name in LINKING_ATTRIBUTES.get(element.tag, ()):
        value = attribute(element, name)
        if value is None:
            continue
        if name == "srcset":
            for url in srcset_urls(value):
                yield name, url
        else:
            yield name, value


def srcset_urls(value: str) -> Iterator[str]:
    """
    The URLs in a `srcset`, without their width or density descriptors.

    A candidate's URL runs to the first whitespace rather than to the first comma, as the
    HTML standard parses it, which is what keeps a `data:` URL (whose payload follows a
    comma) one candidate. A URL ending in a comma has no descriptors.
    """
    position = 0
    while True:
        while position < len(value) and (value[position].isspace() or value[position] == ","):
            position += 1
        start = position
        while position < len(value) and not value[position].isspace():
            position += 1
        url = value[start:position]
        if not url:
            return
        if url.endswith(","):
            yield url.rstrip(",")
            continue
        yield url
        while position < len(value) and value[position] != ",":
            position += 1


def unresolved(
    base: str,
    url: str,
    served: Mapping[str, str],
    pages: Mapping[str, Node],
    anchors: dict[str, frozenset[str]],
) -> str | None:
    """
    Why `url`, written on the page served at `base`, does not resolve, or `None` when it
    does or is external.

    `served` maps each URL the site serves to its path. `anchors` caches each target
    page's fragment names, so a page linked from every other page is walked once rather
    than once per link.
    """
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return None
    target = served.get(unquote(urljoin(base, parts.path)) if parts.path else base)
    if target is None:
        return "no such path"
    if not parts.fragment or target not in pages:
        return None
    fragment = unquote(parts.fragment)
    if fragment.lower() == TOP_OF_PAGE:
        return None
    if target not in anchors:
        anchors[target] = fragment_names(pages[target])
    if fragment not in anchors[target]:
        return f"no element with id {fragment!r} on {target}"
    return None


def fragment_names(tree: Node) -> frozenset[str]:
    """Every name a `#fragment` can match on a page: each element's `id`, and each `<a name>`."""
    names: set[str] = set()
    for element in elements_in(tree):
        if (identifier := attribute(element, "id")) is not None:
            names.add(identifier)
        if element.tag == "a" and (name := attribute(element, "name")) is not None:
            names.add(name)
    return frozenset(names)
