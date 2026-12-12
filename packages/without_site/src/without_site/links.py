"""
Checking a site's internal links, over its pages as trees, once every path is known.

The one place this package reads a whole site rather than one file: whether a link
resolves, and whether a path is linked at all, depends on every other page, so these
run after the build, over the trees the script still holds, reading them through
`without_html`'s readers.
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
from without_site.redirects import Redirect

# The attributes that name a URL a browser follows or fetches, by element. `srcset`
# holds several URLs, so it is read by `srcset_urls`; the rest hold one. Attributes that
# name a URL nobody fetches (`cite` on a blockquote) are left out, since a stale one
# breaks nothing a reader sees.
LINKING_ATTRIBUTES: Mapping[str, tuple[str, ...]] = frozendict(
    {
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
)

# The fragment a browser resolves with no element to match: `#top` scrolls to the top of
# the page, by the HTML standard's rule for indicated parts of a document, matched
# case-insensitively. A bare `#` does too, and never reaches the comparison.
TOP_OF_PAGE = "top"


@dataclass(frozen=True, slots=True)
class BrokenLink:
    """
    One internal link that does not resolve: where it is, what it says, and why.

    A redirect whose target does not resolve is one too, with its source as `page` and
    `redirect` as `attribute`.
    """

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


def check_links(
    pages: Mapping[str, Node],
    known: Iterable[str],
    *,
    layout: Layout = DIRECTORY_INDEX,
    redirects: Iterable[Redirect] = (),
) -> None:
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

    A link to a redirect's source is followed to its target, as a browser follows it,
    with the target's fragment if it has one and the link's otherwise. Each redirect is
    checked as well: its internal target has to resolve, without redirecting again, and
    its source must not be a URL the site serves, which the redirect would hide.

    Links inside `Markup` are not read, since the tree holds a string there rather than
    elements: raw HTML passed through from markdown is the author's to check.
    """
    served = {layout.url_for(path): path for path in known}
    moved = {redirect.source: redirect for redirect in redirects}
    anchors: dict[str, frozenset[str]] = {}
    broken: list[BrokenLink] = []
    for redirect in moved.values():
        reason = unredirected(redirect, served, pages, anchors, moved)
        if reason is not None:
            broken.append(BrokenLink(redirect.source, "redirect", redirect.target, reason))
    # Why each absolute-path link fails, or `None`: the answer does not depend on the
    # page it is on, and most pages repeat the same navigation and asset links.
    reasons: dict[str, str | None] = {}
    for page, tree in pages.items():
        base = layout.url_for(page)
        for element in elements_in(tree):
            for name, url in urls_of(element):
                if is_absolute_path(url):
                    if url not in reasons:
                        reasons[url] = unresolved(base, url, served, pages, anchors, moved)
                    reason = reasons[url]
                else:
                    reason = unresolved(base, url, served, pages, anchors, moved)
                if reason is not None:
                    broken.append(BrokenLink(page, name, url, reason))
    if broken:
        raise BrokenLinksError(tuple(broken))


def check_reachable(
    pages: Mapping[str, Node],
    paths: Iterable[str],
    *,
    roots: Iterable[str],
    layout: Layout = DIRECTORY_INDEX,
    redirects: Iterable[Redirect] = (),
) -> None:
    """
    Raise naming every one of `paths` that no chain of links reaches from `roots`.

    ```python
    check_reachable(pages, files, roots=["/", "/404.html", "/robots.txt", "/sitemap.xml"])
    ```

    `roots` are the paths something outside the site's own links asks for: the home
    page, the error page a host serves, and the files crawlers and feed readers fetch by
    name. Every page they link to is reached, and every path a reached page links to,
    so a page nothing links to, an image left behind by an edit, or a whole section cut
    off from the navigation is named here rather than discovered by a reader who never
    finds it.

    Links are followed as `check_links` reads them, redirects included; one that does
    not resolve reaches nothing, and is `check_links`'s to report. Only pages in `pages`
    have links to follow. Call it before `with_precompressed`, whose copies nothing
    links to, since a host serves each in its original's place. Raises `ValueError` for
    a root that is not one of `paths`.
    """
    paths = tuple(paths)
    served = {layout.url_for(path): path for path in paths}
    moved = {redirect.source: redirect for redirect in redirects}
    roots = tuple(roots)
    missing = [root for root in roots if root not in paths]
    if missing:
        raise ValueError(f"roots that are not among the site's paths: {', '.join(missing)}")
    reached = set(roots)
    pending = [root for root in roots if root in pages]
    # The path each absolute-path link lands on, which does not depend on the page it is on.
    targets: dict[str, str | None] = {}
    while pending:
        page = pending.pop()
        base = layout.url_for(page)
        for element in elements_in(pages[page]):
            for _, url in urls_of(element):
                if is_absolute_path(url) and url in targets:
                    target = targets[url]
                else:
                    location = link_location(base, url, moved)
                    target = None if location is None else served.get(location[0])
                    if is_absolute_path(url):
                        targets[url] = target
                if target is not None and target not in reached:
                    reached.add(target)
                    if target in pages:
                        pending.append(target)
    unreached = [path for path in paths if path not in reached]
    if unreached:
        raise ValueError(f"paths no link reaches from the roots: {', '.join(unreached)}")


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


def is_absolute_path(url: str) -> bool:
    """
    Whether `url` is an absolute-path reference (`/posts/a/`), which lands on the same
    path from every page, since it names no scheme or host and replaces the base's path.
    """
    return url.startswith("/") and not url.startswith("//")


def link_location(base: str, url: str, moved: Mapping[str, Redirect]) -> tuple[str, str] | None:
    """
    Where a browser lands following `url` from the page served at `base`, as a decoded
    URL path and fragment, or `None` when it leaves the site.

    A link to a redirect's source lands at the redirect's target, once: a target that
    redirects again is left for `check_links` to refuse.
    """
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        return None
    path = unquote(urljoin(base, parts.path)) if parts.path else base
    fragment = unquote(parts.fragment)
    redirect = moved.get(path)
    if redirect is None:
        return path, fragment
    return redirect_location(redirect, fragment)


def redirect_location(redirect: Redirect, fragment: str) -> tuple[str, str] | None:
    """
    Where `redirect` sends a browser that arrived with `fragment`, or `None` when its
    target is off the site. The target's own fragment wins, as it does in a browser.
    """
    parts = urlsplit(redirect.target)
    if parts.scheme:
        return None
    return parts.path, unquote(parts.fragment) or fragment


def unresolved(
    base: str,
    url: str,
    served: Mapping[str, str],
    pages: Mapping[str, Node],
    anchors: dict[str, frozenset[str]],
    moved: Mapping[str, Redirect],
) -> str | None:
    """
    Why `url`, written on the page served at `base`, does not resolve, or `None` when it
    does or is external.

    `served` maps each URL the site serves to its path, and `moved` each redirect's
    source to the redirect. `anchors` caches each target page's fragment names, so a
    page linked from every other page is walked once rather than once per link.
    """
    location = link_location(base, url, moved)
    if location is None:
        return None
    return unlocated(location, served, pages, anchors, moved)


def unredirected(
    redirect: Redirect,
    served: Mapping[str, str],
    pages: Mapping[str, Node],
    anchors: dict[str, frozenset[str]],
    moved: Mapping[str, Redirect],
) -> str | None:
    """Why `redirect` is broken (it hides a served file, or its target does not resolve), or `None`."""
    hidden = served.get(redirect.source)
    if hidden is not None:
        return f"its source is the URL of {hidden}, which the redirect hides"
    location = redirect_location(redirect, "")
    if location is None:
        return None
    return unlocated(location, served, pages, anchors, moved)


def unlocated(
    location: tuple[str, str],
    served: Mapping[str, str],
    pages: Mapping[str, Node],
    anchors: dict[str, frozenset[str]],
    moved: Mapping[str, Redirect],
) -> str | None:
    """Why a decoded URL path and fragment name nothing the site serves, or `None` when they do."""
    path, fragment = location
    if path in moved:
        return "it redirects again"
    target = served.get(path)
    if target is None:
        return "no such path"
    if not fragment or target not in pages:
        return None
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
