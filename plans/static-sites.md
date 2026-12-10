# Static sites from `without-html` trees
Artifact: https://claude.ai/code/artifact/ff55c795-ea1b-427f-bc85-40dfccfb9469

A static site generator for the `without` family,
built so that the HTML tree is the interface and every source of content
(markdown, Python modules, data files) is a function that produces one.
This plan covers the shape of the core, the first two consumers,
and the first slice to build.
It does not yet cover search, theming, or deployment.

## The problem with starting from markdown

Generators in the mkdocs mould start from markdown,
so everything else has to become markdown to take part.
This repository's own [`docs/hooks.py`](../docs/hooks.py) shows the cost:
the package dependency graph is rendered *as a markdown string*
holding a mermaid fence,
and each API reference page is a markdown string holding a `::: module` directive
that mkdocstrings later finds and expands.
A plugin that wants to change a page has to look inside markdown text,
because no structured form of the page exists for it to hold.
The asymmetry is in which side is the source of truth:
markdown is the hub and structured data is the spoke that gets flattened into it.

Inverting that is the whole design.
The page is a `without_html` tree,
and markdown is one leaf converter among several,
called by whoever happens to hold a markdown string:
a blog post's body, a guide, or a docstring inside an API reference page.
A docs generator reads Python and emits trees directly,
and never writes markdown only so that something else can parse it back.

## The shape

```mermaid
flowchart TD
    md[markdown files] --> fn
    py[Python modules] --> fn
    data[data files] --> fn
    fn["page functions: args -> Node"] --> site["Site: path -> Page"]
    site -->|build| built["Built: path -> rendered tree or bytes"]
    built -->|"transforms: link check, fingerprinting, sitemap, feed"| built
    built --> write["write(built, dir)"]
    built --> serve["serve: inventory + serve_asset"]
    site -->|dev loop| serve
```

### A page is a function and its arguments

A `Page` is a value holding the URL path,
a function that produces the page's tree,
and the arguments to call it with:

```python
@dataclass(frozen=True)
class Page[*Args]:
    path: str
    render: Callable[[*Args], Node]
    args: tuple[*Args]

    @classmethod
    def of(cls, path: str, render: Callable[[*Args], Node], *args: *Args) -> Page[*Args]: ...
```

A `File` is the same shape for anything that is not HTML:
a path, a media type, and a function returning `bytes`.

Holding the function and its arguments apart, rather than the finished tree,
is what makes the page a recipe instead of a result, and buys three things:

- **The cache key is the arguments.**
  The [`without-html` caching guidance](../docs/without-html/index.md#caching-is-yours-not-this-layers)
  already argues for caching at the component boundary,
  keyed on arguments rather than on the tree,
  because the key is small and a hit skips construction as well as rendering.
  A `Page` is that boundary made explicit,
  so an incremental build can compare a page's `(render, args)` with the last build's
  and skip it when they match.
  The last build is itself a value, so this needs no cache object:
  `build(site, previous=built)` reuses every output whose page is unchanged.
  A frozen dataclass compares and hashes by content,
  which `functools.partial` does not (it compares by identity),
  so a dedicated value is needed rather than a partial.
- **Rendering can be lazy.**
  A dev server can render only the page a browser asked for.
- **The site can be inspected before anything renders.**
  The set of paths is known up front, so a link check or a sitemap
  has its key set without rendering a page.

The arguments carry what the page depends on: a parsed post,
a module's API description, the site's navigation.
That makes their hashability a requirement,
and makes the args the place a page has to declare
what it reads.
A page function that reads a file the args do not mention
is invisible to the cache, which is the same rule `without-dag` states for node keys.

A change to the *function's code* is not in the key.
In the dev loop that is answered by rebuilding from a fresh process on code change;
whether something finer is worth it waits for a measurement.

### `Site` and `Built` are two values

A `Site` maps URL paths to `Page`s and is pure declaration.
`build(site)` calls every page and produces a `Built` value:
URL paths mapped to a rendered tree, or to bytes for non-HTML resources
(stylesheets, images, a feed).
Transforms that need the trees run on `Built`, as `Built -> Built` functions
composed by ordinary calls, with no hook registry:

- **Link checking** walks every `a[href]`, `img[src]`, and `link[href]`
  and fails the build when an internal target is not a key.
  Walking the tree instead of re-parsing rendered HTML is the
  optionality `without-html` charges its build cost for.
- **Fingerprinting** renames an asset to a content-hashed name
  and rewrites every reference to it with `with_attributes`.
- **Derived resources** (`sitemap.xml`, an Atom feed, a `404.html`)
  are pure functions of the site,
  so they are recovered from it instead of being maintained beside it.

### Shells

- **`write(built, directory)`** renders to bytes and writes a tree of files.
  It owns the mapping from URL path to file path
  (`/posts/foo/` to `posts/foo/index.html`, or to `posts/foo.html`),
  since that depends on the host and is not a page's business.
  It builds into a temporary directory and swaps it into place,
  so a failed build never leaves half a site behind.
- **Serving** writes the build to a temporary directory and serves it
  with `without-asgi`'s `inventory` and `serve_asset`.
  The dev server then serves the bytes a deploy would,
  with the existing conditional, range, compression, and trailing-slash handling.
  `Asset` is backed by a file (`path: Path`),
  so this needs no change to `without-asgi`;
  teaching it to hold bytes in memory waits until writing to disk shows up as a cost.
- **The dev loop** is where the stream vocabulary earns its place:
  file changes are events, and the current site is a behavior a server samples.
  The watcher is a `Stream` of change events over a set of directory trees,
  written for this package:
  `without-configmap`'s `watch_config` is shaped around one mount's
  `..data` symlink swap, which is too narrow for a tree of content.
  Live reload is an SSE stream (`event_stream`) announcing that the site moved on.

## Sources are leaf converters

### Markdown

A markdown converter turns a markdown string into a `Node` tree,
not into `Markup`.
`Markup` is easier to produce, but it is opaque,
and every transform above (link checking, heading anchors,
table-of-contents extraction) needs the structure.
The alternatives are real
([markdown-it-py](https://github.com/executablebooks/markdown-it-py),
[mistune](https://github.com/lepture/mistune),
[Python-Markdown](https://github.com/Python-Markdown/markdown))
and trade CommonMark conformance against extensions and speed,
but a converter is written against one parser's token stream,
so the parser is not freely swappable behind one function.
The first converter reads markdown-it-py's tokens,
and the configured parser (which extensions are enabled) is its argument;
another parser would be another converter producing the same trees.
A tokens-to-nodes renderer is useful outside a static site too
(rendering user content in a `without-web` app),
which argues for it being its own package.

Frontmatter parses into a type the caller supplies,
with no defaults, since it is inbound data.
TOML through `tomllib` adds no dependency; YAML is a caller's choice.

### Python

An API reference generator reads modules and emits trees directly:
a signature becomes elements, not a markdown code fence,
and a docstring goes through the markdown converter as a leaf.
A cross-reference in a docstring is an ordinary markdown link with a `py:` target
(``[`Node`](py:without_html.Node)``),
so the converter needs no hook for it:
a tree transform rewrites each `py:` link to the page and anchor that documents the name,
and the link check then proves every one of them resolves.
The same transform covers the guides,
since they come out of the same converter.
No docstring in the repository uses mkdocstrings' `[text][dotted.name]` form yet,
so choosing a different syntax migrates nothing.
Whether to import modules and use `inspect`,
or read them statically with [griffe](https://github.com/mkdocstrings/griffe)
(which mkdocstrings uses), is open.

## What a user writes

Sketches of the code a site's author writes for common effects.
`without_html` names are real;
everything from `without_site` and `without_markdown` is a proposal,
and the point is the shape of the user's code, not the exact names.

### One page

```python
from pathlib import Path

from without_html import DOCTYPE, Node, body, h1, head, html, title
from without_site import Page, Site, build, write


def home() -> Node:
    return [DOCTYPE, html(children=[head(children=title(children="Hello")), body(children=h1(children="Hello"))])]


write(build(Site.of([Page.of("/", home)])), Path("public"))
```

`DOCTYPE` is in the page function rather than added by the writer,
so the bytes on disk are exactly what the function said.

### A layout is a function

```python
def layout(page_title: str, content: Node) -> Node:
    return [
        DOCTYPE,
        html(
            attrs={"lang": "en"},
            children=[
                head(
                    children=[
                        meta(attrs={"charset": "utf-8"}),
                        title(children=page_title),
                        link(attrs={"rel": "stylesheet", "href": "/style.css"}),
                    ]
                ),
                body(
                    children=[
                        nav(
                            children=[
                                a(attrs={"href": "/"}, children="Home"),
                                a(attrs={"href": "/tags/"}, children="Tags"),
                            ]
                        ),
                        main(children=content),
                    ]
                ),
            ],
        ),
    ]
```

There is no `{% extends %}` or `{% block %}`:
a section with its own sidebar is another function that calls `layout`.

### Posts from markdown with frontmatter

```python
import tomllib
from dataclasses import dataclass
from datetime import date

from markdown_it import MarkdownIt
from without_html import Child
from without_markdown import from_markdown_it, split_frontmatter

to_nodes = from_markdown_it(MarkdownIt("commonmark").enable("table"))  # str -> tuple[Child, ...]


@dataclass(frozen=True)
class Post:
    slug: str
    title: str
    published: date
    tags: tuple[str, ...]
    body: tuple[Child, ...]


def load_post(path: Path) -> Post:
    front, text = split_frontmatter(path.read_text())
    meta = tomllib.loads(front)  # a missing key raises; use pydantic or msgspec for real parsing
    return Post(path.stem, meta["title"], meta["published"], tuple(meta["tags"]), to_nodes(text))


def post_path(post: Post) -> str:
    return f"/posts/{post.slug}/"


def post_page(post: Post) -> Node:
    published = time(attrs={"datetime": post.published.isoformat()}, children=post.published.strftime("%B %d, %Y"))
    return layout(post.title, article(children=[h1(children=post.title), published, *post.body]))
```

The converter returns a tuple rather than a list,
so a `Post` holding a body is hashable and can be a page's argument.
A path is an ordinary function of the post,
so every page that links to a post computes the same URL the post is written at.

### Indexes, tags, and pagination are ordinary Python

```python
from itertools import batched


def blog(content: Path) -> Site:
    posts = tuple(sorted(map(load_post, content.glob("posts/*.md")), key=lambda p: p.published, reverse=True))
    tags = {tag: tuple(p for p in posts if tag in p.tags) for tag in sorted({t for p in posts for t in p.tags})}
    chunks = tuple(batched(posts, 10))
    return Site.of(
        [
            *(Page.of(post_path(p), post_page, p) for p in posts),
            *(Page.of(f"/tags/{tag}/", tag_page, tag, tagged) for tag, tagged in tags.items()),
            Page.of("/tags/", tag_index, tuple(tags)),
            *(Page.of(index_path(n), index_page, chunk, n, len(chunks)) for n, chunk in enumerate(chunks)),
        ]
    )
```

`Site.of` raises on two pages with the same path.
The arguments double as the dependency record:
editing one post changes its own page, its tag pages, and the index page it is on,
and leaves every other post's page equal to the last build's.

### Static files and a feed

```python
from without_site import File, copy_tree

pages = [
    *copy_tree(Path("static"), "/"),  # one File per file, carrying its bytes
    File.of("/feed.xml", "application/atom+xml", atom_feed, posts[:20]),
]
```

`copy_tree` reads each file's bytes when the site is declared
and makes them the `File`'s argument,
because an argument that is only a `Path` would let the file change
without the page's cache key changing.
The feed is a function of the posts, so it is an ordinary `File`;
a resource that depends on every *output* (a sitemap) is a transform instead, below.

### Changing every page: transforms over the built trees

```python
from without_html import AnyElement, Element, pre
from without_site import check_links, fingerprint, rewrite, with_sitemap


def mermaid(element: AnyElement) -> AnyElement:
    match element:
        case Element(tag="pre", children=(Element(tag="code", attributes=attrs, children=source),)) if (
            "class",
            "language-mermaid",
        ) in attrs:
            return pre(cls="mermaid", children=source)
        case _:
            return element


def external_links(element: AnyElement) -> AnyElement:
    match element:
        case Element(tag="a") if dict(element.attributes).get("href", "").startswith(("http://", "https://")):
            return element.with_attributes(attrs={"rel": "noopener"})
        case _:
            return element


built = build(blog(Path("content")))
built = rewrite(built, mermaid)  # every element of every page, bottom-up
built = rewrite(built, external_links)
built = fingerprint(built, "/style.css")  # -> /style.3f9a1c.css, every href and src rewritten
built = with_sitemap(built, base="https://example.com")
built = check_links(built)  # raises naming every internal href, src, or #fragment that does not resolve
```

This is the plugin system: a function from element to element,
applied by `rewrite`, in an order the author chose.
A mermaid block becomes `<pre class="mermaid">` after markdown conversion,
so the converter has no fence hook and knows nothing about mermaid.

### Choosing how URLs become files

```python
from without_site import directory_index, html_suffix

write(built, Path("public"), file_for=directory_index)  # /posts/a/ -> posts/a/index.html
write(built, Path("public"), file_for=html_suffix)  # /posts/a/ -> posts/a.html
```

### A dev server

```python
import asyncio

from without_site.dev import develop


def load() -> Site:
    return blog(Path("content"))


asyncio.run(develop(load, transform=finish, watch=[Path("content"), Path("static")], port=8123))
```

`develop` calls `load` again when a watched file changes,
builds with `previous=` the last build so unchanged pages are not re-rendered,
writes the result, serves it through `inventory` and `serve_asset`,
and pushes a reload over SSE.
A change to a `.py` file restarts the process,
since a function's code is not part of a page's cache key.
`finish` is the author's `Built -> Built` pipeline from the section above.

### An API reference from Python

```python
import importlib
import inspect


@dataclass(frozen=True)
class Member:
    name: str
    signature: str
    doc: tuple[Child, ...]


def describe(package: str) -> tuple[Member, ...]:
    module = importlib.import_module(package)
    return tuple(
        Member(name, str(inspect.signature(obj)), to_nodes(inspect.getdoc(obj) or ""))
        for name in module.__all__
        if callable(obj := getattr(module, name))
    )


def reference_page(package: str, members: tuple[Member, ...]) -> Node:
    entries = (
        section(attrs={"id": m.name}, children=[h2(children=code(children=f"{m.name}{m.signature}")), *m.doc])
        for m in members
    )
    return layout(f"{package} reference", [h1(children=package), *entries])


def resolve_python(anchors: Mapping[str, str]) -> Callable[[AnyElement], AnyElement]:
    def resolve(element: AnyElement) -> AnyElement:
        match element:
            case Element(tag="a") if (target := dict(element.attributes).get("href", "")).startswith("py:"):
                return element.with_attributes(attrs={"href": anchors[target.removeprefix("py:")]})
            case _:
                return element

    return resolve


packages = {name: describe(name) for name in ("without_html", "without_dag")}
anchors = {f"{p}.{m.name}": f"/{p}/reference/#{m.name}" for p, members in packages.items() for m in members}
site = Site.of([Page.of(f"/{p}/reference/", reference_page, p, ms) for p, ms in packages.items()])
built = check_links(rewrite(build(site), resolve_python(anchors)))
```

A signature becomes elements directly, a docstring goes through the same `to_nodes` as a post,
and a cross-reference is resolved by the same kind of transform as `external_links`.
A `py:` name missing from `anchors` raises a `KeyError`,
and `check_links` proves every `#fragment` exists in the page it points at.
The module object is not the argument, a `Member` tuple is:
a module hashes by identity, so it would never match the last build's.

## Consumers

Two consumers, chosen to pull in different directions:

- **This repository's documentation.**
  It needs guides from markdown, an API reference from Python,
  the package graph from `pyproject.toml` files, navigation, mermaid,
  code highlighting, and search.
  Replacing mkdocs is a large target, so it is the second consumer, not the first.
- **A small hand-written site, such as a blog.**
  It needs markdown posts with frontmatter, an index, tag pages, and a feed,
  and it exercises collections and pagination,
  which here are ordinary Python (`sorted`, `groupby`, slicing)
  rather than framework concepts.

## What this deliberately does not do

- **No template language.** Pages are Python functions returning trees.
- **No theme system or plugin registry.** A transform is a function you call.
- **No configuration file.** The site is a Python program,
  so there is no configuration language to grow conditionals and loops.
- **No mandated directory layout.** A loader that walks a content directory is
  one function you can skip.
- **No asset bundling.** CSS, JavaScript, and Tailwind come from the tools that
  already do them.
- **No async in the core.** Building is CPU-bound work on local files.
  Async belongs in the dev-server shell,
  and in `without-dag` only if a build has to fetch remote data.

## Open questions

- **Package boundaries and names.**
  The core (page, site, build, write) is named for its contents,
  so something like `without-site` rather than `without-ssg`.
  The markdown converter is likely its own package (`without-markdown`).
  The API reference generator is a third.
- **Non-HTML trees.**
  A sitemap and an Atom feed are XML.
  Whether `without-html`'s custom elements stretch to them
  (namespaced tag names, self-closing elements) or they are built as bytes is open.
- **Whether pages are keyed by URL strings or `without-web` `Route` values.**
  Strings keep the core free of `without-web`;
  routes would make links checkable through `url_for`.
  The tree-walk link check covers correctness either way.
- **Freezing a `without-web` app.**
  Driving an app through `asgi_client` and collecting responses into a `Built`
  is a second source for the same value, which is how the interface proves itself.
  It depends on `without-http`, so it does not belong in the core package.
- **Build speed.**
  No measurement exists yet. Rendering is cheap per
  [`just bench-render`](../docs/without-html/index.md#what-it-costs);
  markdown parsing is probably the larger cost, and that is unmeasured.
  Incremental builds wait for a site large enough to need them.

## First slice

Markdown to a written directory, end to end, for one small site.

- [ ] `Page`, `Site`, and `build`, with tests on the pure core
- [ ] `write(built, directory)` with the URL-to-file mapping as an argument
- [ ] A markdown-to-`Node` converter over one parser, with frontmatter into a caller's type
- [ ] Link checking as a `Built -> Built` transform
- [ ] An `integration` example site: posts, an index, and tag pages
- [ ] Serving the build through `inventory` and `serve_asset`
- [ ] A dev loop that rebuilds on file change
