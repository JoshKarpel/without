"""
Redirects from URLs a site no longer serves, as values, and the `_redirects` file
Cloudflare reads them from.

A page that moves keeps its old URL alive with a redirect, so links and bookmarks into
the site go on working. A redirect is a value the script holds, so `check_links`
follows one the way a browser would, `check_preserved` counts one as keeping its source
alive, and `redirects_file` writes the file the host reads them from.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from without_site.headers import plain_path
from without_site.paths import DIRECTORY_INDEX
from without_site.paths import Layout

# The statuses a redirect can answer with: moved permanently (301, 308) or for now
# (302, 307), and see other (303). 307 and 308 keep the request's method; 301 and 302
# let a browser turn a POST into a GET.
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Cloudflare's limits on a `_redirects` file: how many redirects with no splat or
# placeholder it reads, and how long any one line may be.
MAX_REDIRECTS = 2_000
MAX_REDIRECT_LINE = 1_000


@dataclass(frozen=True, slots=True)
class Redirect:
    """
    A request for `source` answered by sending the browser to `target` with `status`.

    `source` is a URL path the site's pages are served at (`/old/`), matched exactly:
    with no splat and no placeholder, it names one URL, which is what lets
    `check_links` and `check_preserved` know what it covers. It holds only characters
    a browser sends without percent-encoding, and no query or fragment, which a host
    does not match on.

    `target` is a URL path on the site, which may carry a query or a fragment
    (`/new/#usage`), or an absolute `http` or `https` URL. A target's fragment replaces
    the one on the link that was followed; with none, the browser keeps the link's.
    """

    source: str
    target: str
    status: int = 301

    def __post_init__(self) -> None:
        if not self.source.startswith("/"):
            raise ValueError(f"a redirect's source is a URL path starting with '/': {self.source!r}")
        plain_path(self.source, "a redirect's source")
        if "*" in self.source:
            raise ValueError(f"a redirect's source names one URL, with no '*': {self.source!r}")
        parts = urlsplit(self.target)
        if parts.scheme or parts.netloc:
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"a redirect's target is a path or an http or https URL: {self.target!r}")
        elif not self.target.startswith("/"):
            raise ValueError(f"a redirect's target is a path or an http or https URL: {self.target!r}")
        else:
            plain_path(parts.path, "a redirect target's path")
        if any(character.isspace() for character in self.target):
            raise ValueError(f"a redirect's target holds no whitespace: {self.target!r}")
        if self.status not in REDIRECT_STATUSES:
            raise ValueError(f"a redirect's status is one of {sorted(REDIRECT_STATUSES)}: {self.status}")


def redirects_file(redirects: Iterable[Redirect]) -> bytes:
    """
    The `_redirects` file that answers each of `redirects`, one line each.

    ```python
    moved = [Redirect("/guide/", "/without-site/"), Redirect("/old-post/", "/posts/new/")]
    check_links(pages, known=files.keys(), redirects=moved)
    files = disjoint(files, {"/_redirects": redirects_file(moved)})
    ```

    Cloudflare answers a redirect before looking for a file, so a redirect whose source
    the site still serves hides that file; `check_links` refuses one. Raises
    `ValueError` for two redirects from one source, which the host would settle by
    taking the first, and past Cloudflare's limits: `MAX_REDIRECTS` redirects, and
    `MAX_REDIRECT_LINE` characters on a line.
    """
    redirects = tuple(redirects)
    if len(redirects) > MAX_REDIRECTS:
        raise ValueError(f"{len(redirects)} redirects is more than the {MAX_REDIRECTS} the host reads")
    repeated = sorted(
        source for source, count in Counter(redirect.source for redirect in redirects).items() if count > 1
    )
    if repeated:
        raise ValueError(f"sources with more than one redirect: {', '.join(repeated)}")
    lines = [f"{redirect.source} {redirect.target} {redirect.status}" for redirect in redirects]
    long = [line for line in lines if len(line) > MAX_REDIRECT_LINE]
    if long:
        raise ValueError(f"lines longer than the {MAX_REDIRECT_LINE} characters the host reads: {', '.join(long)}")
    return "".join(f"{line}\n" for line in lines).encode()


def check_preserved(
    previous: Iterable[str],
    paths: Iterable[str],
    *,
    layout: Layout = DIRECTORY_INDEX,
    redirects: Iterable[Redirect] = (),
) -> None:
    """
    Raise naming every URL in `previous` that the site no longer serves and no redirect
    covers.

    ```python
    check_preserved(previous, files, redirects=moved)
    ```

    `previous` is the URLs an earlier deployment served, as decoded paths, from whatever
    record of them the script keeps: `layout.url_for` over an earlier build's paths, a
    list committed beside the site, or the sitemap it wrote, read back with
    `sitemap_urls`.
    A URL someone may have linked to or bookmarked keeps working when the site still
    serves it, under `layout`, or a redirect's source names it. Each URL is compared
    exactly, so a site that moves from one layout to another redirects from every old
    spelling.
    """
    served = {layout.url_for(path) for path in paths} | {redirect.source for redirect in redirects}
    lost = [url for url in dict.fromkeys(previous) if url not in served]
    if lost:
        raise ValueError(f"URLs that were served before and are neither served nor redirected: {', '.join(lost)}")
