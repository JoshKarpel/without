# without-site

A static site as a mapping from URL paths to bytes. Your own script builds that mapping,
and this package writes it to a directory, reads static files into it, merges the
pieces it is built from, fingerprints its assets, and checks its links. See the
[`without_site` API reference](reference.md) for the full surface.

```python
from pathlib import Path

from without_html import DOCTYPE, Element, body, h1, head, html, link, render, title
from without_site import check_links, check_media_types, disjoint, hashed, read_tree, write


def build_home(style: str) -> Element:
    return html(
        children=[
            head(children=[title(children="Hello"), link(attrs={"rel": "stylesheet", "href": style})]),
            body(children=h1(children="Hello")),
        ]
    )


def site() -> dict[str, bytes]:
    style = hashed("/style.css", Path("style.css").read_bytes())
    pages = {"/": build_home(style.path)}
    files = disjoint(
        {path: render([DOCTYPE, page]).encode() for path, page in pages.items()},
        {style.path: style.content},
        read_tree(Path("static")),
    )
    check_links(pages, known=files.keys())
    check_media_types(files)
    return files


write(site(), Path("public"))
```

It depends on [`without-html`](../without-html/index.md) and on nothing else in the
workspace, and it never sees markdown: a site built from markdown converts it with
[`without-markdown`](../without-markdown/index.md) in the author's own script, and a site
built from Python alone installs no markdown parser.

A complete site in this shape, a blog with posts, paginated indexes, tag pages, and an
Atom feed, is `integration.blog` in the repository's `packages/integration`, written in
the three phases below.

## A site is a mapping from paths to bytes

That mapping is the whole contract. Its keys are URL paths as a browser asks for them,
percent-decoding undone (`/`, `/posts/café/`, `/style.css`), and a path ending in `/` is an
HTML page. A file carries no media type of its own: the path's extension names it, which is
how a static host decides each file's `content-type` and how
[`without-asgi`'s `inventory`](../without-asgi/index.md) does, so a separate field would be
a second copy of the same fact.

There is no site object. The script holds its pages as trees, its posts as whatever type it
parsed them into, and its files as a dictionary, and each step of the build is a function it
calls on them. A function belongs in this package when it takes or returns a site, meaning
a mapping from URL paths to bytes or to trees.

## A build parses, builds, and encodes

A build script falls into three phases. They are a convention, not types the package
defines, and a site with no markdown skips the first:

- **Parse** turns inputs into typed data: a markdown file into a `Post` with its front
  matter in typed fields, a Python module into a description of its API.
- **Build** turns typed data into rich values: a `without-html` `Element` for a page, an
  `xml.etree.ElementTree.Element` for a feed, a Pillow image for a social card.
- **Encode** turns each rich value into bytes, by the call that suits it: `render` with a
  doctype for a page, `ElementTree.tostring` for XML, the image library's `save` for an
  image.

Checks that read the whole site, such as `check_links`, run once every path is known, over
the trees the script still holds.

Caching is the script's too. A parse or build function that takes everything it reads as
arguments can be wrapped in `functools.lru_cache`, so a process that builds the site again
(after an edit, say) rebuilds only what changed. Its arguments have to be hashable, which a
`without-html` tree already is.

## Merging says whether a repeat is a bug

`a | b` keeps `b`'s value for a path both hold. Sometimes that is the intent (a hand-written
page replacing a generated one), and sometimes it is a bug (two posts with the same slug).
`disjoint` is the merge for the second case: it raises naming every path that appears in
more than one mapping, so each merge in a build says which it means.

```python
files = disjoint(pages, assets, {"/feed.xml": feed})
```

It merges any values, so pages held as trees merge the same way as encoded files.

## A fingerprinted asset is a value

`hashed` puts a fingerprint of a file's bytes into its path:

```python
style = hashed("/style.css", Path("style.css").read_bytes())
style.path  # "/style.3f9a1c0b7d2e.css"
```

The fingerprint goes before the suffixes a host reads the file's type from: the media
type's suffix, and a content coding's after it when there is one. So `/bundle.tar.gz`
becomes `/bundle.3f9a1c0b7d2e.tar.gz` and is still served as a gzipped tar, and a dotted
version stays whole (`/jquery-3.7.1.min.3f9a1c0b7d2e.js`).

The path changes exactly when the bytes do, so a host can tell browsers to keep the file
forever (`without_asgi.IMMUTABLE_CACHE_CONTROL`). The page function takes `style.path` as
an argument, the way a `without-web` handler links to a route with `url_for`, so the URL is
known where the page is built rather than found and replaced in every page afterwards. The
`Hashed` value keeps the bytes with the path, so the file written is the one the
fingerprint was computed from; if it is never added to the files, the link check fails.

## Static files are read into the same mapping

Files served as they are on disk (a `robots.txt`, images, fonts) come in through
`read_tree`, which reads every file under a directory, keyed by its URL path:

```python
static = read_tree(Path("static"))  # {"/images/logo.png": b"...", "/robots.txt": b"..."}
fonts = read_tree(Path("fonts"), at="/fonts/")  # {"/fonts/inter.woff2": b"..."}
```

They are then a mapping like any other part of the site, so `disjoint` refuses a static
file at a path the build also makes, and `check_media_types` names one a browser could
not be served. Every file is read, hidden ones included, since `/.well-known/` is a real
place to serve from: leave out what should not be served with a comprehension over the
result. A symlink to a file is read through it, and a symlink to a directory is not
followed. A directory that does not exist raises rather than reading as nothing.

## Checking a site

`check_links(pages, known=files.keys())` raises `BrokenLinksError` naming every internal
link that does not resolve. It reads each page's tree for the attributes a browser follows
or fetches (`href` on links, `src` and `srcset` on images and media, `poster`, and the
rest), so a stylesheet, an image, or a script that was never added to the files fails here
rather than in a browser.

- A link is internal when it names no scheme and no host; external links are not fetched.
- A link has to use the URL the host serves its target at, which the layout says (see
  below): pass `check_links` the same `layout` as `write`.
- A relative link resolves against the URL its page is served at, its query is ignored,
  and it is percent-decoded before the lookup, since the site's keys are decoded paths. A
  page's `<base href>` is not read.
- A `#fragment` on a link to a page in `pages` must match an element's `id`, or an
  `<a name>`, on that page. `#top` needs no element, as in a browser. A fragment on a link
  to a file that is not a page is not checked.
- A trailing slash matters: under the default layout a page is served at `/posts/a/`, and
  a link to `/posts/a` does not resolve to it, even though most hosts would redirect it.

The links are on the error's `links` as `BrokenLink` values, so a tool can show them
without parsing the message. Links inside `Markup`, such as raw HTML a markdown converter
passed through, are not read: the tree holds a string there, not elements.

`check_media_types(files)` raises naming every file whose extension names no media type,
using the same `mimetypes.guess_file_type` `inventory` serves by. A host sends such a file
as `application/octet-stream`, and a browser downloads what was meant to be shown. It is a
check rather than a refusal in `write`, because some such files are deliberate: a host
reads `/CNAME` or `/_redirects` as configuration rather than serving it. Check the files a
browser fetches, then add those.

## Writing replaces the directory

`write(files, directory)` replaces `directory` with a tree holding exactly `files`. How a
page's URL becomes a file, and which URL the host then serves that file at, depends on
the host, so it is an argument, a `Layout`:

```python
write(files, Path("public"))  # DIRECTORY_INDEX: /posts/a/ -> posts/a/index.html, at /posts/a/
write(files, Path("public"), layout=HTML_SUFFIX)  # /posts/a/ -> posts/a.html, at /posts/a
```

Under either, `/` is `index.html` and any other file is written at its own path. A host
with another convention takes a `Layout` of your own: a `file_for` from a URL path to a
relative `PurePosixPath`, and a `url_for` from a path to the URL a link to it has to use.
The two are one value because they describe one host, and `check_links` takes the same
one, so a site written for a host is checked against the URLs that host serves.

Everything that could fail is decided before a byte is written. A key that could land
outside the directory (`..`, an empty or `.` segment, a backslash) raises, and so do two
keys that land on one file (`/a/` and `/a/index.html`) or on a file and a directory (`/a`
and `/a/b`). Files are compared the way macOS compares them by default, ignoring case
and Unicode normalization, so `/Logo.png` and `/logo.png` are refused on every system
rather than written over one another on the ones that fold them.

The files are then written into a temporary directory (under `TMPDIR`), which takes
`directory`'s place once every file is written, so a build that fails partway leaves the
previous site where it was rather than half of a new one, and leaves nothing beside it in
a repository's working tree.

Whatever `directory` held before is deleted, so point it at a build's output and nothing
else. It refuses a directory that holds the working directory, the likeliest way to point
it somewhere else by mistake, and a path that is a file rather than a directory. That guard is against a typo, not against a script set on
deleting something; nothing else checks what the directory held.

## What this deliberately does not do

- **No site object, resource type, or dependency graph.** The script holds the site, and
  its call order is the graph: a page linking to a fingerprinted stylesheet is built after
  the stylesheet is hashed.
- **No hooks, events, or plugin registry.** Every step is a function the author calls, in
  the author's script.
- **No template language or theme.** Pages are Python functions returning trees, and a
  theme is a package of such functions plus its CSS and JavaScript as a mapping of bytes.
- **No configuration file and no mandated directory layout.** The site is a Python program,
  and where its sources live is the program's business.
- **No asset pipeline.** CSS and JavaScript come from the tools that already build them; the
  script calls them and hashes what they produce.
