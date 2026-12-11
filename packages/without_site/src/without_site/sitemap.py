"""
A sitemap of a site's pages, one of the files only a whole site can produce.

Returned as an `xml.etree.ElementTree.Element` rather than bytes, like any other built
value, so the script encodes it where it encodes everything else.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable
from urllib.parse import quote

from without_site.paths import DIRECTORY_INDEX
from without_site.paths import Layout
from without_site.paths import is_page
from without_site.paths import segments_of

SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"

# The most URLs the sitemaps protocol allows in one file. A site past it needs a sitemap
# index over several files, which is a different document.
MAX_SITEMAP_URLS = 50_000


def sitemap(paths: Iterable[str], base: str, *, layout: Layout = DIRECTORY_INDEX) -> ET.Element:
    """
    A sitemap listing every page in `paths`, at the absolute URL a host serves it at.

    ```python
    document = ET.tostring(sitemap(pages, "https://example.com"), encoding="utf-8", xml_declaration=True)
    files = disjoint(files, {"/sitemap.xml": document})
    ```

    Only pages (paths ending in `/`) are listed, so `paths` can be every path the site
    writes. Each URL is `base` (a scheme and host, with no trailing slash) followed by
    the URL `layout` serves the page at, percent-encoded, since a site's keys are
    decoded paths and a sitemap holds URLs: `/posts/café/` is listed as
    `/posts/caf%C3%A9/`. The pages are listed in the order `paths` gives them.

    Raises `ValueError` past `MAX_SITEMAP_URLS` pages, which the protocol allows in
    one file, and for a `base` ending in `/`, which would double every path's slash.
    """
    if base.endswith("/"):
        raise ValueError(f"a sitemap's base has no trailing slash: {base!r}")
    pages = [path for path in paths if is_page(path)]
    if len(pages) > MAX_SITEMAP_URLS:
        raise ValueError(f"{len(pages)} pages is more than the {MAX_SITEMAP_URLS} one sitemap can list")
    urlset = ET.Element("urlset", xmlns=SITEMAP_NAMESPACE)
    for page in pages:
        segments_of(page)
        ET.SubElement(ET.SubElement(urlset, "url"), "loc").text = f"{base}{quote(layout.url_for(page))}"
    return urlset
