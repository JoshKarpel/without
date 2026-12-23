# without-site

`without-site` holds the parts you would build a static site generator from.
Each part is a function that your own build script calls,
so you use the ones you need and replace the ones you don't.

The functions share one value: a site is a mapping from URL paths to bytes.
Your script builds the mapping,
with pages from [`without-html`](../without_html),
markdown from [`without-markdown`](../without_markdown),
and anything else from whichever library makes it.
`without-site` provides functions for the rest:

- fingerprint and precompress assets, and read static files from disk
- build a sitemap, an Atom feed, and the `_headers` and `_redirects` files
  that some hosts read
- check links, media types, unlinked files, and URLs an earlier build served
- write the site to a directory

The `without-site[dev]` extra adds two servers.
One rebuilds the site as you edit it and reloads the browser.
The other previews the written output.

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

There is no site object, no hooks, and no configuration file.
The build is a function you write, and it calls every step.

The [`without-site` guide](https://without.help/without-site/)
covers the shape of a build, what `write` replaces, what each check reads,
and how the development server works.
The [API reference](https://without.help/without-site/reference/)
lists every function and type.
