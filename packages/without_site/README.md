# without-site

The parts you would build a static site generator from, rather than another generator:
each is a function your own script calls, so writing your own mkdocs is assembling the
ones you need. They share one value, a static site as a mapping from URL paths to bytes.
Your own script builds that mapping
(pages with [`without-html`](../without_html), markdown with
[`without-markdown`](../without_markdown), and anything else with whatever library makes
it), and this package writes it, reads static files into it, merges it, fingerprints and
precompresses its assets, lists its pages in a sitemap and its entries in an Atom feed,
writes the `_headers` and `_redirects` files its host reads, and checks it. The
`without-site[dev]` extra adds a development server that rebuilds the site as you edit it
and reloads the browser, and a preview of the written output.

```python
from pathlib import Path

from without_html import DOCTYPE, render
from without_site import check_links, check_media_types, disjoint, hashed, with_precompressed, write

style = hashed("/style.css", Path("style.css").read_bytes())  # style.path == "/style.3f9a1c0b7d2e.css"
pages = {"/": build_home(style.path), "/about/": build_about(style.path)}  # trees
files = disjoint(
    {path: render([DOCTYPE, page]).encode() for path, page in pages.items()},
    {style.path: style.content},
)

check_links(pages, known=files.keys())  # raises naming every internal link that does not resolve
check_media_types(files)  # raises naming every file a host could not give a content-type
files = with_precompressed(files)  # adds the .br, .zst, and .gz copies a host serves
write(files, Path("public"))  # /about/ -> public/about/index.html
```

There is no site object, no hooks, and no configuration file: the build is a function
you write and call, and every step in it is a function call you can see.

See the [`without-site` guide](https://without.help/without-site/)
(with the [API reference](https://without.help/without-site/reference/))
for the shape of a build, what `write` replaces, what the link check reads, and how the
development server serves a build.
