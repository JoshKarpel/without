# without-site

The parts you would build a static site generator from,
rather than another generator. mkdocs fuses reading markdown,
rendering it into a theme, checking links, writing a sitemap,
and serving with live reload into one program,
which calls your code only at the points it chose.
Here each of those is a function your own script calls,
so writing your own mkdocs is assembling the parts you need
and replacing the ones you don't: the
[stack of thin layers](../philosophy.md#layers-you-can-descend-remix-and-replace)
the `without` packages are built as, applied to static sites.
Markdown is [`without-markdown`](../without-markdown/index.md)'s,
and a theme is your own functions returning `without-html` trees.

The parts share one value: a site is a mapping from URL paths to bytes.
Your script builds it, and this package writes it to a directory,
reads static files into it, merges the pieces it is built from,
fingerprints and precompresses its assets, lists its pages in a sitemap
and its entries in a feed, checks that its links resolve and reach every file,
tells its host which headers and redirects to serve,
and serves it while you edit it.
See the [`without_site` API reference](reference.md) for the full surface.

```python
from pathlib import Path

from without_html import DOCTYPE, Element, body, h1, head, html, link, render, title
from without_site import check_links, check_media_types, disjoint, hashed, read_tree, with_precompressed, write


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
    return with_precompressed(files)


write(site(), Path("public"))
```

It depends on [`without-html`](../without-html/index.md)
for pages and on [`without-asgi`](../without-asgi/index.md),
whose rules for serving files the precompressed copies follow,
and it never sees markdown: a site built from markdown converts it
with [`without-markdown`](../without-markdown/index.md)
in the author's own script,
and a site built from Python alone installs no markdown parser.
The development server is the `without-site[dev]` extra,
which adds `without-http`, `without-streams`,
and [`without-watch`](../without-watch/index.md).

A complete site in this shape, a blog with posts, paginated indexes, tag pages,
an Atom feed, a sitemap, and its host's `_headers` and `_redirects` files,
is `integration.blog` in the repository's `packages/integration`,
written in the three phases below.
`python -m integration.blog` serves it with the development server.

## A site is a mapping from paths to bytes

That mapping is the whole contract.
Its keys are URL paths as a browser asks for them, percent-decoding undone (`/`,
`/posts/café/`, `/style.css`), and a path ending in `/` is an HTML page.
A file carries no media type of its own: the path's extension names it,
which is how a static host decides each file's `content-type`
and how [`without-asgi`'s `inventory`](../without-asgi/index.md) does,
so a separate field would be a second copy of the same fact.

There is no site object.
The script holds its pages as trees,
its posts as whatever type it parsed them into, and its files as a dictionary,
and each step of the build is a function it calls on them.
A function belongs in this package when it takes or returns a site,
meaning a mapping from URL paths to bytes or to trees.

## A build parses, builds, and encodes

A build script falls into three phases.
They are a convention, not types the package defines, and a site
whose pages are written in Python, with no inputs to read, skips the first:

- **Parse** turns inputs into typed data:
  a markdown file into a `Post` with its front matter in typed fields,
  a Python module into a description of its API.
- **Build** turns typed data into rich values:
  a `without-html` `Element` for a page,
  an `xml.etree.ElementTree.Element` for a feed,
  a Pillow image for a social card.
- **Encode** turns each rich value into bytes, by the call that suits it:
  `render` with a doctype for a page, `ElementTree.tostring` for XML,
  the image library's `save` for an image.

Checks that read the whole site, such as `check_links`,
run once every path is known, over the trees the script still holds.

Caching is the script's too.
A parse or build function that takes everything it reads
as arguments can be wrapped in `functools.lru_cache`, so a process
that builds the site again (after an edit, say) rebuilds only what changed.
Its arguments have to be hashable, which a `without-html` tree already is.

## Merging says whether a repeat is a bug

`a | b` keeps `b`'s value for a path both hold.
Sometimes that is the intent (a hand-written page replacing a generated one),
and sometimes it is a bug (two posts with the same slug).
`disjoint` is the merge for the second case:
it raises naming every path that appears in more than one mapping,
so each merge in a build says which it means.

```python
files = disjoint(pages, assets, {"/feed.xml": feed})
```

It merges any values,
so pages held as trees merge the same way as encoded files.

## A fingerprinted asset is a value

`hashed` puts a fingerprint of a file's bytes into its path:

```python
style = hashed("/style.css", Path("style.css").read_bytes())
style.path  # "/style.3f9a1c0b7d2e.css"
```

The fingerprint goes before the suffixes a host reads the file's type from:
the media type's suffix, and a content coding's after it when there is one.
So `/bundle.tar.gz` becomes `/bundle.3f9a1c0b7d2e.tar.gz` and is still served
as a gzipped tar, and a dotted version stays whole
(`/jquery-3.7.1.min.3f9a1c0b7d2e.js`).

The path changes exactly when the bytes do,
so a host can tell browsers to keep the file forever
(`without_asgi.IMMUTABLE_CACHE_CONTROL`).
The page function takes `style.path` as an argument,
the way a `without-web` handler links to a route with `url_for`,
so the URL is known where the page is built rather than found
and replaced in every page afterwards.
The `Hashed` value keeps the bytes with the path,
so the file written is the one the fingerprint was computed from;
if it is never added to the files, the link check fails.

`style.integrity`
is the file's [subresource integrity](https://www.w3.org/TR/SRI/) value,
which a `<link>` or `<script>` carries so a browser refuses a copy
whose bytes were altered anywhere between the build and the page:

```python
link(attrs={"rel": "stylesheet", "href": style.path, "integrity": style.integrity})
```

Nothing remembers which paths were fingerprinted.
The script holds the `Hashed` values,
so it passes their paths on wherever they are needed,
such as to `immutable_rules`
(see [Telling the host how to serve it](#telling-the-host-how-to-serve-it)).

## Static files are read into the same mapping

Files served as they are on disk (a `robots.txt`, images, fonts)
come in through `read_tree`,
which reads every file under a directory, keyed by its URL path:

```python
static = read_tree(Path("static"))  # {"/images/logo.png": b"...", "/robots.txt": b"..."}
fonts = read_tree(Path("fonts"), at="/fonts/")  # {"/fonts/inter.woff2": b"..."}
```

They are then a mapping like any other part of the site,
so `disjoint` refuses a static file at a path the build also makes,
and `check_media_types` names one a browser could not be served.
Every file is read, hidden ones included,
since `/.well-known/` is a real place to serve from:
leave out what should not be served with a comprehension over the result.
A symlink to a file is read through it,
and a symlink to a directory is not followed.
A directory that does not exist raises rather than reading as nothing.

## A sitemap lists the pages

`sitemap(pages, base)` returns the
[sitemaps protocol](https://www.sitemaps.org/protocol.html)
document for a site's pages as an `xml.etree.ElementTree.Element`,
so the script encodes it where it encodes its feed:

```python
document = ElementTree.tostring(sitemap(pages, "https://example.com"), xml_declaration=True, encoding="utf-8")
files = disjoint(files, {"/sitemap.xml": document})
```

It lists only pages, the paths ending in `/`,
so passing every path the site writes is fine.
Each is listed at the absolute URL a host serves it at: `base` (a scheme
and host with no trailing slash) and the URL the `layout` gives the page,
percent-encoded, since a site's keys are decoded paths and a sitemap holds URLs.
One sitemap holds at most `MAX_SITEMAP_URLS` (50,000) pages,
and a larger site raises rather than writing one a search engine would reject.

`sitemap_urls(document, base)` reads one back
into the decoded paths it was built from,
so the sitemap an earlier deployment wrote is a record of the URLs it served
(see [`check_preserved`](#telling-the-host-how-to-serve-it)).
It takes the document's bytes and makes no request:
where they come from is your script's choice.

## A feed lists the entries

`atom_feed(entries, ...)` returns an
[Atom](https://www.rfc-editor.org/rfc/rfc4287) feed as an `ElementTree` element,
encoded where the sitemap is.
Each entry is an `AtomEntry`:

```python
entries = [
    AtomEntry(id=f"{base}{path}", title=post.title, updated=post.updated, link=f"{base}{path}") for path, post in newest
]
feed = atom_feed(
    entries,
    feed_id=f"{base}/",
    title="A blog",
    updated=max(entry.updated for entry in entries),
    link=f"{base}/",
    self_link=f"{base}/feed.xml",
    authors=["A. Author"],
)
```

What the format requires is required here.
An entry has a link to its page, its body as a tree (`content`, sent as HTML),
or both; every entry has an author, its own or the feed's;
and every timestamp has a timezone, since one without names no instant.
A feed that breaks one of these raises when it is built,
rather than reaching a reader that drops it.
An entry's `id` names it for good, so it stays the same when the entry is edited
or moves, and `updated` is given rather than computed,
since an edit that removes an entry changes the feed too.
A reader resolves the links in `content` against nothing in particular,
so a body whose links are relative to the site goes out as a link instead.

## Checking a site

`check_links(pages, known=files.keys())` raises `BrokenLinksError` naming every
internal link that does not resolve.
It reads each page's tree for the attributes a browser follows or fetches
(`href` on links, `src` and `srcset` on images and media, `poster`,
and the rest), so a stylesheet, an image, or a script
that was never added to the files fails here rather than in a browser.

- A link is internal when it names no scheme and no host;
  external links are not fetched.
- A link has to use the URL the host serves its target at, which the layout says
  (see below): pass `check_links` the same `layout` as `write`.
- A relative link resolves against the URL its page is served at,
  its query is ignored, and it is percent-decoded before the lookup,
  since the site's keys are decoded paths.
  A page's `<base href>` is not read.
- A `#fragment` on a link to a page in `pages` must match an element's `id`,
  or an `<a name>`, on that page.
  `#top` needs no element, as in a browser.
  A fragment on a link to a file that is not a page is not checked.
- A trailing slash matters:
  under the default layout a page is served at `/posts/a/`,
  and a link to `/posts/a` does not resolve to it,
  even though most hosts would redirect it.

The links are on the error's `links` as `BrokenLink` values,
so a tool can show them without parsing the message.
Links inside `Markup`, such as raw HTML a markdown converter passed through,
are not read: the tree holds a string there, not elements.

Pass the site's redirects (see [below](#telling-the-host-how-to-serve-it))
as `redirects=`, and a link to a redirect's source is followed to its target,
as a browser follows it.
Each redirect is checked too:
its target has to resolve without redirecting again,
and its source must not be a URL the site serves, which the redirect would hide.

`check_reachable(pages, files, roots=[...])` raises naming every path no chain
of links reaches from `roots`: a page nothing links to,
an image an edit left behind, or a section cut off from the navigation.

```python
check_reachable(pages, files, roots=["/", "/404.html", "/robots.txt", "/sitemap.xml"])
```

The roots are the paths something outside the site's own links asks for,
so the list of them is the list of the site's entry points,
and anything else has to be linked from one of them.
It follows links the way `check_links` reads them, redirects included;
a link that does not resolve reaches nothing, and is `check_links`'s to report.

`check_media_types(files)` raises naming every file
whose extension names no media type,
using the same `mimetypes.guess_file_type` `inventory` serves by.
A host sends such a file as `application/octet-stream`,
and a browser downloads what was meant to be shown.
It is a check rather than a refusal in `write`,
because some such files are deliberate:
a host reads `/CNAME` or `/_redirects` as configuration rather than serving it.
Check the files a browser fetches, then add those.

## Precompressing for the host

A host that serves files from disk can negotiate `content-encoding`
from compressed copies beside them: nginx's `gzip_static` serves `style.css.gz`,
and [`without-asgi`'s `inventory`](../without-asgi/index.md)
serves `style.css.br`, `.zst`, and `.gz`.
`with_precompressed(files)` adds those copies, so the slow, thorough compression
(brotli at quality 11, zstd at level 19, gzip at level 9)
happens once in the build rather than per request or per process start:

```python
files = with_precompressed(files)  # adds /style.3f9a1c0b7d2e.css.br, .zst, and .gz
```

It follows `inventory`'s rules,
so a site written with the copies is served from them
rather than compressed again:
a copy is made for a file whose media type is compressible (text, JSON, XML,
JavaScript, SVG), whose bytes are not already in a coding (`logo.svgz`),
and that the coding makes smaller.
A page's copy goes beside the file the `layout` writes it as
(`/posts/a/index.html.br`), so pass it the same `layout` as `write`.
The copies come after every original,
so `write` writes each after the file it encodes,
and a host comparing modification times sees it as current.

Not every host does this.
Cloudflare compresses responses itself on the way to each visitor,
and its documentation describes no negotiation from copies beside a file,
so a site deployed there leaves `with_precompressed` out:
the copies would only be uploaded and served at URLs of their own.

Call it last, after `check_links`, `check_media_types`, and `check_reachable`:
the copies add nothing to check, nothing links to them,
and `mimetypes` names no type for `.zst`.
The second argument maps each coding to the function that compresses into it
(`BUILD_COMPRESSORS` by default), which is where a build caches compression:
wrapping each function in `functools.lru_cache` makes a rebuild
in the same process compress only the files whose bytes changed,
as `integration.blog` does.
The files are compressed on a pool of threads, since brotli, zstd,
and zlib release the GIL while they work,
so each function is called from several threads at once.
An `lru_cache` is safe there,
though two threads that miss on the same bytes at once both compress them.

## Telling the host how to serve it

A static host reads a few files as configuration rather than serving them.
Cloudflare (Workers static assets and Pages) reads two,
in a format Netlify originated:
`_headers`, which says which response headers to send with which URLs,
and `_redirects`, which says which URLs to answer with a redirect.
Both are values here,
checked against the site's own paths and written as bytes like any other file:

```python
style = hashed("/assets/style.css", Path("style.css").read_bytes())
moved = [Redirect("/guide/", "/without-site/")]
check_links(pages, known=files.keys(), redirects=moved)
rules = [*immutable_rules([style.path], files), HeaderRule("/*", {"X-Frame-Options": "DENY"})]
files = disjoint(files, {"/_headers": headers_file(rules, files), "/_redirects": redirects_file(moved)})
```

A `HeaderRule` is a URL pattern,
with at most one `*` matching any run of characters,
and the headers every response it matches carries.
`headers_file` refuses a rule that matches none of the site's URLs,
which sends nothing and is usually a typo,
and a header two rules both set on one URL.
Cloudflare sends every matching rule's headers
and joins a repeated one with a comma, which suits a list and breaks a policy:
two `Cache-Control` values joined cache
by whichever directive a cache reads first, and nothing reports it.
So a header has one rule per URL that sets it.

`immutable_rules(fingerprinted, files)` is the cache policy
for fingerprinted files: `Cache-Control: public, max-age=31536000, immutable`,
since such a file's path changes whenever its bytes do.
It takes the paths the script's `Hashed` values hold,
and writes as few rules as the site allows:
one `/assets/*` rule when every file under `/assets/` is fingerprinted,
and a rule per file for one that sits beside other files.
Cloudflare reads at most `MAX_HEADER_RULES` (100) rules,
so a site with many fingerprinted files keeps them under one directory.
Every other file gets the host's default, which revalidates on every use.

A `Redirect` answers a request for its `source` by sending the browser
to its `target`, with a 301 unless told otherwise.
A source names exactly one URL, with no splat and no placeholder,
so `check_links` and `check_preserved` know what it covers.
`redirects_file` refuses two redirects from one source.
Cloudflare answers a redirect before looking for a file,
and does not apply `_headers` to it.

Patterns and redirect sources hold only characters a browser sends
without percent-encoding them,
since how the host matches an encoded path against one is not documented:
a pattern that never matched would fail silently, so one that might is refused.

`check_preserved(previous, files, redirects=moved)` raises naming every URL an
earlier deployment served that the site neither serves nor redirects,
so a reorganization cannot quietly break the links and bookmarks into it.
`previous` is whatever record
of the earlier deployment's URLs your script keeps:
`layout.url_for` over the paths of an earlier build,
a list committed beside the site, or the sitemap that deployment wrote,
read back with `sitemap_urls`:

```python
previous = sitemap_urls(Path("last-deploy/sitemap.xml").read_bytes(), "https://example.com")
check_preserved(previous, files, redirects=moved)
```

## Comparing builds

`diff(previous, current)` names the paths one build adds, removes,
and changes from another, as a `Diff` of three sets.
A deploy uploads what it adds and changes,
and the development server compares each build with the one
before it this way to tell a stylesheet edit from one that changes a page.

```python
changes = diff(read_tree(Path("public")), files)
```

## Writing replaces the directory

`write(files, directory)` replaces `directory`
with a tree holding exactly `files`.
How a page's URL becomes a file, and which URL the host then serves
that file at, depends on the host, so it is an argument, a `Layout`:

```python
write(files, Path("public"))  # DIRECTORY_INDEX: /posts/a/ -> posts/a/index.html, at /posts/a/
write(files, Path("public"), layout=HTML_SUFFIX)  # /posts/a/ -> posts/a.html, at /posts/a
```

Under either, `/` is `index.html` and any other file is written at its own path.
A host with another convention takes a `Layout` of your own:
a `file_for` from a URL path to a relative `PurePosixPath`,
and a `url_for` from a path to the URL a link to it has to use.
The two are one value because they describe one host,
and `check_links` takes the same one,
so a site written for a host is checked against the URLs that host serves.

Everything that could fail is decided before a byte is written.
A key that could land outside the directory (`..`, an empty or `.` segment,
a backslash) raises, and so do two keys that land on one file
(`/a/` and `/a/index.html`) or on a file and a directory (`/a` and `/a/b`).
Files are compared the way macOS compares them by default,
ignoring case and Unicode normalization,
so `/Logo.png` and `/logo.png` are refused on every system rather
than written over one another on the ones that fold them.

The files are then written into a temporary directory (under `TMPDIR`),
which takes `directory`'s place once every file is written,
so a build that fails partway leaves the previous site where it was
rather than half of a new one,
and leaves nothing beside it in a repository's working tree.

Whatever `directory` held before is deleted,
so point it at a build's output and nothing else.
It refuses a directory that holds the working directory,
the likeliest way to point it somewhere else by mistake,
and a path that is a file rather than a directory.
That guard is against a typo, not against a script set on deleting something;
nothing else checks what the directory held.

## Developing with live reload

`develop` is the development server, in the `without-site[dev]` extra.
It calls the same function a deploy writes, serves the result,
rebuilds when a watched file changes, and reloads the browser:

```python
import asyncio

from without_site.dev import develop

asyncio.run(develop(site, watch=[Path("content"), Path("static")], port=8000))
```

`site` takes no arguments (`functools.partial` binds any),
and is called in a worker thread,
so serving and the reload stream carry on during a rebuild.
The process stays alive between rebuilds, which
is what lets the script's `lru_cache`s make a rebuild cost only what changed.

That only works for what the build reads,
so `watch` holds the content and not the code.
No cache key holds a function's code,
so after an edit to `site` or anything it calls,
a rebuild in the same process would serve the old code's output;
the process has to start again.
Restarting a process when its code changes is a job of its own,
so `develop` leaves it to whatever runs the script.
The `without-watch` command, from the `without-watch[cli]` extra,
restarts it on a change to any `.py` file under the paths it is given:

```console
$ without-watch --select '*.py' -- python build.py
```

Keep the two sets of paths apart.
`develop` rebuilds on a change to anything under `watch`,
so a `.py` file there would also start a rebuild with the old code just
before the restart.
A page open in the browser reloads once the new process is serving,
since its reload script tells one process's builds from another's.

Each build is written to a directory of its own
and served the way a static host serves it:
every file but the pages through `without-asgi`'s `inventory` and `serve_asset`,
with their content coding, conditional, range, and trailing-slash handling,
and the precompressed copies.
Pages are served from memory instead, each with a small script added
before its closing `</body>` that listens on an [SSE](../without-asgi/sse.md)
stream and reloads the page when a new build is served.
Pass the `layout` the site is deployed with,
so pages are served at the URLs the host serves them at.

A rebuild whose only differences from the build before are stylesheets
(and their precompressed copies) reloads just the stylesheets,
so the page keeps its scroll position and whatever state a script gave it;
any other difference reloads the page.
A fingerprinted stylesheet's URL is in every page that links to it,
so an edit to one changes the pages too and reloads them.

A build that raises is logged, the last good build keeps serving,
and the error is shown over the page in the browser until a build succeeds.
When the first build fails, every request is answered with the error.

`developing(site, watch=...)` is the same server as an async context manager
that yields the running `Server`,
for a script that runs it alongside something else,
and `development_app` is its ASGI application alone, for any server.

## Previewing what was written

`preview(directory)` serves a directory `write` produced,
also in the `dev` extra:

```python
write(site(), Path("public"))
asyncio.run(preview(Path("public"), port=8001))
```

Where `develop` serves pages from memory with a script added,
this serves exactly the files on disk, at the URLs the `layout` names,
through `inventory` with its precompressed copies, validators,
and range handling: what a deployment on `without-asgi` sends.
A host with header rules, redirects,
or a cache policy of its own applies them on top, which this does not imitate.
`previewing` and `preview_app` are the same server as a context manager
and as an ASGI application.

## What this deliberately does not do

- **No site object, resource type, or dependency graph.**
  The script holds the site, and its call order is the graph:
  a page linking to a fingerprinted stylesheet is built
  after the stylesheet is hashed.
- **No hooks, events, or plugin registry.**
  Every step is a function the author calls, in the author's script.
- **No template language or theme.**
  Pages are Python functions returning trees,
  and a theme is a package of such functions plus its CSS
  and JavaScript as a mapping of bytes.
- **No configuration file and no mandated directory layout.**
  The site is a Python program,
  and where its sources live is the program's business.
- **No asset pipeline.**
  CSS and JavaScript come from the tools that already build them;
  the script calls them and hashes what they produce.
