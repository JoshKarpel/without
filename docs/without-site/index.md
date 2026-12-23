# without-site

`without-site` holds the parts you would build a static site generator from.
A generator such as mkdocs combines reading markdown, applying a theme,
checking links, writing a sitemap, and live reload in one program.
That program calls your code only at the points it chose.
Here each part is a function that your own build script calls,
so you use the ones you need and replace the ones you don't.
This is the project's
[stack of thin layers](../philosophy.md#layers-you-can-descend-remix-and-replace),
applied to static sites.

The functions share one value: a site is a mapping from URL paths to bytes.
Your script builds the mapping.
`without-site` merges its pieces, checks it, compresses it,
writes it to a directory, and serves it while you edit.
The [`without_site` API reference](reference.md)
lists every function and type.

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

For a complete site, read `integration.blog` in `packages/integration`.
It is a blog with posts, paginated indexes, tag pages, an Atom feed, a sitemap,
and `_headers` and `_redirects` files for its host.
`python -m integration.blog` serves it with the development server.

## What it depends on

- [`without-html`](../without-html/index.md) provides the page trees.
  A theme is your own functions that return them.
- [`without-asgi`](../without-asgi/index.md)
  defines the rules for serving files,
  which the precompressed copies follow.
- The `without-site[dev]` extra installs the development server
  and what it needs: `without-async`, `without-http`, `without-streams`,
  and [`without-watch`](../without-watch/index.md).

`without-site` never handles markdown.
If your site is written in markdown, your script converts it
with [`without-markdown`](../without-markdown/index.md).
If it is written in Python alone, you don't install a markdown parser.

## A site is a mapping from paths to bytes

Each key is a URL path, percent-decoded:
`/`, `/posts/café/`, or `/style.css`.
A path that ends in `/` is an HTML page.
Each value is that file's bytes.

A file has no separate field for its media type,
because the extension in its path already names it.
Static hosts choose a file's `content-type` the same way,
and so does [`without-asgi`'s `inventory`](../without-asgi/index.md).

There is no site object.
Your script holds its pages as trees, its posts as whatever type it parsed,
and its files as a dictionary, and it calls a function for each step.
A function belongs in this package when it takes or returns a site:
a mapping from URL paths to bytes or to trees.

## A build parses, builds, and encodes

A build script usually has three phases.
They are a convention rather than types the package defines:

- **Parse** turns inputs into typed data:
  a markdown file into a `Post` with typed front matter,
  or a Python module into a description of its API.
  A site whose pages are written in Python skips this phase.
- **Build** turns typed data into rich values:
  a `without-html` `Element` for a page,
  an `xml.etree.ElementTree.Element` for a feed,
  or a Pillow image for a social card.
- **Encode** turns each rich value into bytes:
  `render` with a doctype for a page, `ElementTree.tostring` for XML,
  or the image library's `save` for an image.

Checks that read the whole site, such as `check_links`,
run once your script knows every path.
They read the trees, so keep those until the checks have run.

### Cache a build with `lru_cache`

If your script builds the site repeatedly in one process,
such as after each edit, wrap its parse and build functions
in `functools.lru_cache`.
A rebuild then repeats only the work whose inputs changed.
Each cached function has to take everything it reads as arguments,
and the arguments have to be hashable.
A `without-html` tree already is.

## Merging says whether a repeat is a bug

When two mappings hold the same path, `a | b` keeps the value from `b`.
That is right when a hand-written page replaces a generated one.
It hides a bug when two posts have the same slug.
For the second case, use `disjoint`,
which raises an error naming every path that appears more than once:

```python
files = disjoint(pages, assets, {"/feed.xml": feed})
```

`disjoint` merges mappings with any values,
so you can merge pages held as trees as well as encoded files.

## A fingerprinted asset is a value

A browser can keep a file forever if its URL changes whenever its bytes do.
`hashed` puts a fingerprint of the bytes into the path:

```python
style = hashed("/style.css", Path("style.css").read_bytes())
style.path  # "/style.3f9a1c0b7d2e.css"
```

Pass `style.path` to the function that builds the page,
as a `without-web` handler links to a route with `url_for`.
The page is then built with the final URL,
and nothing has to search and replace it in the output.
To tell browsers to keep the file, send
`without_asgi.IMMUTABLE_CACHE_CONTROL` with it.
[`immutable_rules`](#telling-the-host-how-to-serve-it)
does that for a host that reads a `_headers` file.

`hashed` returns a `Hashed` value that holds the bytes with the path,
so the file you write is the one the fingerprint was computed from.
Nothing else records which paths were fingerprinted,
so keep the `Hashed` values and pass their paths wherever you need them.
If you forget to add one to the files, `check_links` fails.

The fingerprint goes before the suffixes that a host reads the file's type from.
`/bundle.tar.gz` becomes `/bundle.3f9a1c0b7d2e.tar.gz`,
so it is still served as a gzipped tar.
A version number stays whole, as in `/jquery-3.7.1.min.3f9a1c0b7d2e.js`.

### Subresource integrity

`style.integrity` is the file's
[subresource integrity](https://www.w3.org/TR/SRI/) value.
Put it on a `<link>` or `<script>`,
and the browser refuses a copy whose bytes were altered after the build:

```python
link(attrs={"rel": "stylesheet", "href": style.path, "integrity": style.integrity})
```

## Static files are read into the same mapping

Some files are served as they are on disk, such as `robots.txt`, images,
and fonts.
`read_tree` reads every file under a directory, keyed by its URL path:

```python
static = read_tree(Path("static"))  # {"/images/logo.png": b"...", "/robots.txt": b"..."}
fonts = read_tree(Path("fonts"), at="/fonts/")  # {"/fonts/inter.woff2": b"..."}
```

The result is a mapping like any other part of the site.
`disjoint` refuses a static file at a path that the build also makes,
and `check_media_types` names one whose type a host couldn't determine.

- Hidden files are included, since a site can serve from `/.well-known/`.
  To leave files out, filter the result with a comprehension.
- A symlink to a file is read through.
  A symlink to a directory is not followed.
- A directory that doesn't exist raises an error.

## A sitemap lists the pages

`sitemap(pages, base)` returns a document in the
[sitemaps protocol](https://www.sitemaps.org/protocol.html).
It is an `xml.etree.ElementTree.Element`, which your script encodes:

```python
document = ElementTree.tostring(sitemap(pages, "https://example.com"), xml_declaration=True, encoding="utf-8")
files = disjoint(files, {"/sitemap.xml": document})
```

It lists only pages, the paths ending in `/`,
so you can pass it every path the site writes.
`base` is a scheme and host with no trailing slash.
Each page is listed at `base` plus the URL that the
[`layout`](#writing-replaces-the-directory) gives it, percent-encoded.

The protocol allows at most 50,000 pages in one sitemap (`MAX_SITEMAP_URLS`).
`sitemap` raises an error for a larger site
rather than writing a file that a search engine would reject.

`sitemap_urls(document, base)` does the reverse:
it reads a sitemap's bytes back into decoded paths.
The sitemap that an earlier deployment wrote is therefore a record
of the URLs it served, which [`check_preserved`](#keep-old-urls-working) can use.
It makes no request, so your script fetches or stores the document itself.

## A feed lists the entries

`atom_feed(entries, ...)` returns an
[Atom](https://www.rfc-editor.org/rfc/rfc4287) feed as an `ElementTree` element,
which you encode as you do the sitemap.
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

A feed reader might drop a feed that breaks the format's rules,
so building the feed raises an error for each of these:

- an entry with neither a link to its page (`link`)
  nor its body as a tree (`content`, which is sent as HTML)
- an entry with no author, in a feed that has none either
- a timestamp with no timezone, since it doesn't name an instant

Three fields need some care:

- **`id`** identifies an entry permanently.
  Keep it the same when you edit the entry or move its page.
- **`updated`** on the feed is an argument rather than computed from the entries,
  because removing an entry changes the feed too.
- **`content`** needs absolute links.
  A reader has no page to resolve a relative link against,
  so give the entry a `link` instead if its body has relative ones.

## Checking a site

### Find broken links with `check_links`

`check_links(pages, known=files.keys())` raises `BrokenLinksError`
naming every internal link that doesn't resolve.
It reads each page's tree for the attributes that a browser follows or fetches:
`href` on links, `src` and `srcset` on images and media, `poster`,
and the others in
[`LINKING_ATTRIBUTES`](https://github.com/JoshKarpel/without/blob/1322eff96ae575c02ba0f057bba4edc4e7b0674d/packages/without_site/src/without_site/links.py#L32-L48).
If a page uses a stylesheet, image, or script that you never added to the files,
the build fails.

These rules decide what a link has to look like:

- A link is internal if it names no scheme and no host.
  External links aren't fetched.
- A link has to use the URL that the host serves its target at.
  Pass `check_links` the same [`layout`](#writing-replaces-the-directory)
  as `write`.
- Trailing slashes matter.
  Under the default layout a page is served at `/posts/a/`,
  so a link to `/posts/a` doesn't resolve,
  even though most hosts would redirect it.
- A relative link resolves against its page's URL.
  Its query is ignored, and it is percent-decoded before the lookup.
- A `#fragment` on a link to a page in `pages` has to match an element's `id`,
  or an `<a name>`, on that page.
  `#top` needs no element, as in a browser.

It doesn't check three things:

- a fragment on a link to a file that isn't a page
- a page's `<base href>`, so relative links on such a page
  are resolved against the page itself
- links inside `Markup`, such as raw HTML from a markdown converter,
  because the tree holds a string there rather than elements

The error's `links` attribute holds the broken links as `BrokenLink` values,
so a tool can show them without parsing the message.

If your site has [redirects](#send-redirects), pass them as `redirects=`.
A link to a redirect's source then follows it to its target,
as a browser would.
`check_links` also checks each redirect.
Its target has to resolve without redirecting again,
and its source can't be a URL that the site serves,
because the redirect would hide that file.

### Find unlinked files with `check_reachable`

`check_reachable(pages, files, roots=[...])` raises an error
naming every path that no chain of links reaches from `roots`.
It finds a page nothing links to, an image left behind by an edit,
or a section cut off from the navigation.

```python
check_reachable(pages, files, roots=["/", "/404.html", "/robots.txt", "/sitemap.xml"])
```

The roots are the paths that something other than the site's own links requests,
such as the home page or a file that crawlers fetch by name.
Every other file has to be linked, directly or indirectly, from one of them.

Links are read as `check_links` reads them, redirects included.
A link that doesn't resolve reaches nothing,
and `check_reachable` leaves it for `check_links` to report.

### Find files with no media type

`check_media_types(files)` raises an error naming every file
whose extension doesn't name a media type.
A host sends such a file as `application/octet-stream`,
and a browser downloads what you meant it to show.

Some files are deliberately like that:
a host reads `/CNAME` or `/_redirects` as configuration.
For that reason `write` doesn't refuse them.
Check the files that a browser fetches first, then add those.

The check uses the standard library's `mimetypes.guess_file_type`,
as `inventory` does.
That function also reads the operating system's own tables,
such as `/etc/mime.types`,
so an unusual extension can pass on one machine and fail on another.

## Precompressing for the host

Some hosts can serve a compressed copy of a file that sits beside it.
nginx's
[`gzip_static`](https://nginx.org/en/docs/http/ngx_http_gzip_static_module.html)
serves `style.css.gz`,
and [`without-asgi`'s `inventory`](../without-asgi/index.md)
serves `style.css.br`, `.zst`, and `.gz`.
`with_precompressed` adds those copies.
The slow, thorough compression then happens once, in the build,
rather than for each request or each time a server starts:

```python
files = with_precompressed(files)  # adds /style.3f9a1c0b7d2e.css.br, .zst, and .gz
```

Check whether your host uses such copies first.
Cloudflare
[compresses responses itself](https://developers.cloudflare.com/speed/optimization/content/compression/),
and its documentation describes no way to serve copies from beside a file.
On Cloudflare, leave `with_precompressed` out,
since the copies would only be served at URLs of their own.

### Which files get a copy

The rules are `inventory`'s,
so `inventory` serves the copies rather than compressing the files again.
A file gets a copy in a coding if all of these are true:

- its media type is compressible, such as text, JSON, XML, JavaScript, or SVG
- its bytes aren't already compressed, as `logo.svgz`'s are
- the coding makes it smaller

A page's copy goes beside the file that the `layout` writes it as,
such as `/posts/a/index.html.br`.
Pass the same `layout` as you pass to `write`.

### When to call it

Call `with_precompressed` last,
after `check_links`, `check_media_types`, and `check_reachable`.
Nothing links to the copies, so `check_reachable` would report them.
The standard library's table names no type for `.zst`,
so on some machines `check_media_types` would too.

In the result, each copy comes after its original.
`write` keeps that order, so a host that compares modification times
sees the copy as current.

### Change or cache the compression

The second argument maps each coding to the function that compresses into it.
The default, `BUILD_COMPRESSORS`,
uses brotli at quality 11, zstd at level 19, and gzip at level 9.

To cache compression between rebuilds in one process,
wrap each function in `functools.lru_cache`, as `integration.blog` does.
A rebuild then compresses only the files whose bytes changed.

A pool of threads compresses the files,
since brotli, zstd, and zlib release the GIL while they work.
Your functions are therefore called from several threads at once.
An `lru_cache` is safe there,
though two threads that miss on the same bytes both compress them.

## Telling the host how to serve it

Cloudflare's Workers static assets and Pages read two files as configuration,
in a format that Netlify originated:

- [`_headers`](https://developers.cloudflare.com/workers/static-assets/headers/)
  says which response headers to send with which URLs.
- [`_redirects`](https://developers.cloudflare.com/workers/static-assets/redirects/)
  says which URLs to answer with a redirect.

You build both from values,
which are checked against the site's own paths and then written as bytes:

```python
style = hashed("/assets/style.css", Path("style.css").read_bytes())
moved = [Redirect("/guide/", "/without-site/")]
check_links(pages, known=files.keys(), redirects=moved)
rules = [*immutable_rules([style.path], files), HeaderRule("/*", {"X-Frame-Options": "DENY"})]
files = disjoint(files, {"/_headers": headers_file(rules, files), "/_redirects": redirects_file(moved)})
```

Header patterns and redirect sources
can hold only characters that a browser sends without percent-encoding.
Cloudflare doesn't document how it matches an encoded path,
and a pattern that never matched would fail silently.

### Send headers

A `HeaderRule` is a URL pattern and the headers to send with every response
whose URL matches it.
A pattern can hold one `*`, which matches any run of characters.

`headers_file` raises an error for two mistakes:

- **A rule that matches none of the site's URLs.**
  It would send nothing, and it is usually a typo.
- **Two rules that set the same header on one URL.**
  Cloudflare sends the headers of every matching rule,
  and joins a repeated header's values with a comma.
  That works for a list, but not for a policy.
  A cache that receives two joined `Cache-Control` values
  follows whichever directive it reads first, and nothing reports the conflict.

### Keep fingerprinted files in the browser's cache

`immutable_rules(fingerprinted, files)`
returns the header rules for fingerprinted files.
They send `Cache-Control: public, max-age=31536000, immutable`.
Pass it the paths from your script's `Hashed` values.

It returns as few rules as the site allows.
If every file under `/assets/` is fingerprinted, one `/assets/*` rule covers them.
A fingerprinted file that sits beside other files needs a rule of its own.
Cloudflare reads at most 100 rules (`MAX_HEADER_RULES`),
so if you have many fingerprinted files, keep them in a directory of their own.

Every other file gets the host's default policy.
On Cloudflare that makes a browser revalidate the file each time it uses it.

### Send redirects

A `Redirect` sends a request for its `source` to its `target`.
The status is 301 unless you pass another.

A source names exactly one URL, with no wildcard and no placeholder,
so `check_links` and `check_preserved` know what it covers.
`redirects_file` raises an error for two redirects from one source.

Cloudflare applies a redirect before it looks for a file
or applies `_headers`.

### Keep old URLs working

When you reorganize a site, links and bookmarks into it can break.
`check_preserved(previous, files, redirects=moved)` raises an error
naming every URL in `previous` that the site neither serves nor redirects.

`previous` is whatever record you keep of an earlier deployment's URLs:

- `layout.url_for` applied to the paths of an earlier build
- a list committed beside the site
- the sitemap that the deployment wrote, read back with `sitemap_urls`

```python
previous = sitemap_urls(Path("last-deploy/sitemap.xml").read_bytes(), "https://example.com")
check_preserved(previous, files, redirects=moved)
```

## Comparing builds

`diff(previous, current)` returns a `Diff` of three sets:
the paths that were added, removed, and changed.
A deploy script can use it to upload only what changed:

```python
changes = diff(read_tree(Path("public")), files)
```

The development server uses it to tell a stylesheet edit
from one that changes a page.

## Writing replaces the directory

`write(files, directory)` replaces `directory`
with a tree that holds exactly `files`.
Everything the directory held before is deleted,
so point `write` at a build's output directory and nothing else.

It refuses a path that is a file,
and a directory that holds the working directory,
which is the likeliest mistake.
Nothing else checks what the directory held.

### Choose a layout for your host

Hosts differ in which file they serve for a page's URL.
A `Layout` describes one host's convention:

```python
write(files, Path("public"))  # DIRECTORY_INDEX: /posts/a/ -> posts/a/index.html, at /posts/a/
write(files, Path("public"), layout=HTML_SUFFIX)  # /posts/a/ -> posts/a.html, at /posts/a
```

Under both layouts, `/` is `index.html`,
and a file that isn't a page is written at its own path.

If your host has another convention, build a `Layout` from two functions:

- `file_for` takes a URL path and returns the relative `PurePosixPath`
  to write it at.
- `url_for` takes a URL path and returns the URL that a link to it has to use.

They are one value because they describe the same host.
Pass the same layout to `check_links`,
so links are checked against the URLs your host serves.

### What stops a write

`write` checks the whole layout before it writes anything.
It raises an error for:

- a path that could land outside the directory:
  one with a `..`, `.`, or empty segment, or a backslash
- two paths that land on one file, such as `/a/` and `/a/index.html`
- two paths where one needs a file and the other a directory of the same name,
  such as `/a` and `/a/b`

Files are compared as macOS compares them by default,
ignoring case and Unicode normalization.
`/Logo.png` and `/logo.png` are therefore refused on every system.
On a system that ignores case, one would silently overwrite the other.

### What happens if a write fails partway

`write` first writes the files into a temporary directory, under `TMPDIR`.
That directory replaces `directory` once every file is written.
If a file fails to write, the previous site is untouched
and nothing is left in your repository.

The replacement itself is a move and two renames beside `directory`.
A failure there, such as a full disk,
can leave a hidden directory next to it, holding a partial copy or the old site.

## Developing with live reload

`develop` is the development server, from the `without-site[dev]` extra.
It calls the same function that your deploy writes from, serves the result,
rebuilds when a watched file changes, and reloads the browser:

```python
import asyncio

from without_site.dev import develop

asyncio.run(develop(site, watch=[Path("content"), Path("static")], port=8000))
```

`site` takes no arguments.
Use `functools.partial` to bind any it needs.
`develop` calls it in a worker thread, so pages are still served during a rebuild.
The process keeps running between rebuilds,
so your script's `lru_cache`s keep their contents.

### Restart when the code changes

Put what the build _reads_ in `watch`, and leave out the code.
A cache key doesn't include a function's code.
After you edit `site` or anything it calls,
a rebuild in the same process would serve the old code's output.

To pick up a code change, restart the process.
The [`without-watch`](../without-watch/index.md) command,
from the `without-watch[cli]` extra, does that when a `.py` file changes:

```console
$ without-watch --select '*.py' -- python build.py
```

Keep `.py` files out of the directories in `watch`.
Otherwise an edit to one also starts a rebuild with the old code,
just before the restart.
A page open in the browser reloads once the new process is serving.

### How a build is served

`develop` writes each build to a directory of its own
and serves it as a static host would.
Every file except the pages goes through `without-asgi`'s `inventory`
and `serve_asset`.
They handle content codings, precompressed copies, conditional requests,
range requests, and trailing slashes.

Pages are served from memory, with a small script added before `</body>`.
The script listens on an [SSE](../without-asgi/sse.md) stream
and reloads the page when a new build is served.
Pass the `layout` that you deploy with,
so pages are served at the same URLs as on your host.

If only stylesheets changed, the script reloads them without reloading the page.
The page keeps its scroll position and any state its scripts hold.
A fingerprinted stylesheet doesn't benefit,
because an edit changes its URL in every page that links to it.

### When a build fails

If a build raises an error, `develop` logs it
and keeps serving the last good build.
The browser shows the error over the page until a build succeeds.
If the first build fails, every request gets a page showing the error.

### Run the server from your own code

- `developing(site, watch=...)` is the same server
  as an async context manager that yields the running `Server`.
  Use it in a script that does something else while serving.
- `development_app` is the ASGI application alone, for any ASGI server.

## Previewing what was written

`preview(directory)` serves a directory that `write` produced.
It is also in the `dev` extra:

```python
write(site(), Path("public"))
asyncio.run(preview(Path("public"), port=8001))
```

Unlike `develop`, it serves exactly the files on disk,
at the URLs that the `layout` names.
It reads the directory once, at startup,
so restart it after you write a new build.

It serves files through `inventory`, as a deployment on `without-asgi` does,
with precompressed copies, validators, and range requests.
If your host adds headers, redirects, or a cache policy,
`preview` doesn't reproduce them.

`previewing` is the same server as an async context manager,
and `preview_app` is the ASGI application alone.

## What this deliberately does not do

- **No site object, resource type, or dependency graph.**
  Your script holds the site, and the order of its calls is the graph.
  A page that links to a fingerprinted stylesheet
  is built after the stylesheet is hashed.
- **No hooks, events, or plugin registry.**
  Your script calls every step.
- **No template language or theme.**
  A page is a Python function that returns a tree.
  A theme is a package of those functions,
  with its CSS and JavaScript as a mapping of bytes.
- **No configuration file and no required directory layout.**
  The site is a Python program, which decides where its sources live.
- **No asset pipeline.**
  Your script calls the tools that build your CSS and JavaScript,
  and hashes what they produce.
