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

## No hooks: the author writes the build

The second inversion matters as much as the first.
mkdocs owns the build's main loop and lets code in only at the points it chose,
as hooks and plugin events (`on_files`, `on_page_markdown`, `on_post_build`, and the rest).
This repository's `docs/hooks.py` adds its generated pages by implementing `on_files`,
because that is the event that happens to run at the right moment.
An index page, a tag page, or a feed is then a plugin,
written against the framework's event order and switched on in its YAML.

Here the site's author writes the main loop, so there is nothing to hook into.
The author's own code declares the site,
every step after that is a function the author calls,
and steps run in the order of the lines:

```python
site = posts(Path("content"))
site = site.with_pages(copy_tree(Path("static"), "/"))
site = with_tag_pages(site)
site = with_index(site, per_page=10)
site = with_feed(site, limit=20)

built = build(site)
built = rewrite(built, mermaid)
built = rewrite(built, external_links)
built = fingerprint(built, "/style.css")
built = with_sitemap(built, base="https://example.com")
built = check_links(built)

write(built, Path("public"), file_for=directory_index)
```

An index generator is not a plugin.
It is a function from a site to a site with more pages in it,
called on the partially built site like any other transform.
A function the library ships (`check_links`, `with_sitemap`)
has exactly the standing of one the author writes (`with_tag_pages`):
neither registers anything,
and either can be dropped, reordered, or replaced by editing one line.
That is the test for anything proposed for the library:
it is a function the author calls, never a point the library calls out of.

This is the [simple-not-easy](../PHILOSOPHY.md#the-tools-we-build-it-with) point
about who holds the continuation.
A build is at the rim: the code after `build(...)` is the author's,
so the honest shape is a script.
Turning it into events, so that every step looks like a plugin,
makes the library look uniform and takes the control flow away from the author.

### Zensical rejects hooks too, by a different route

[Zensical](https://zensical.org/), from the Material for MkDocs team,
is the closest prior art: an mkdocs replacement whose
[launch post](https://github.com/squidfunk/mkdocs-material/blob/72dc8e97f18e85171f42704becd43cd9454d58de/docs/blog/posts/zensical.md)
names the same limit, that "practically all plugins have side effects,
making it impossible to parallelize builds."
Its runtime, [ZRX](https://github.com/zensical/zrx), is a Rust reactive-streams engine,
and its [`Module` trait](https://github.com/zensical/zrx/blob/98506a837d437d330a7c66dc322520b9c0904c10/crates/zrx-module/src/module.rs#L87-L102)
rejects hooks in so many words:
"our design doesn't come with a fixed number of extension points,
but allows users to create their own extension points through subscriptions."
A module has one entry point, `setup(ctx)`,
which builds a workflow of stream transformations;
a typed source added through the context
"automatically subscribes to matching streams from other modules,"
and the scheduler orders modules topologically
and recomputes the plan when one is attached or detached.

Both designs drop fixed hooks; they differ on who wires the steps together.
Zensical keeps inversion of control: the scheduler owns the main loop,
and a module joins it by subscribing to a type,
so which module feeds which is decided by matching rather than written anywhere.
That is what lets a technical writer add a module in configuration
without writing a program,
and what gives the scheduler a dataflow graph to compute differential builds from.
Here the author writes the wiring as calls,
which costs that audience (a site's author has to write Python)
and buys a build whose order and data flow can be read in one file,
with nothing joined to anything by type matching.
That is the [no-registry stance](../PHILOSOPHY.md#components-travel-because-they-are-self-contained-values)
applied to build steps.

Three more of their findings bear on this plan:

- **Markdown is the cost centre.**
  Their launch post reports initial builds that can be slower than mkdocs'
  while Python Markdown remains in the loop,
  and their [roadmap](https://zensical.org/roadmap/) is building a Rust parser
  compatible with Python Markdown, reported as more than 50x faster.
  That supports this plan's guess that parsing, not rendering, will dominate a build.
- **They are moving toward components.**
  The roadmap plans a component system usable in markdown and in site templates,
  and a template engine built on components;
  today they keep Material's Jinja templates for compatibility.
  A page as a tree of component calls is where this plan starts.
- **The module API is not public yet.**
  The module system shipped inside ZRX in March 2026,
  the public Python module API is still listed as "up next" and Spark-first,
  and 0.1.0 (November 2026) began their stable release line.
  So their extension model is not yet something a third party can write against.

## The shape

```mermaid
flowchart TD
    md[markdown files] --> fn
    py[Python modules] --> fn
    data[data files] --> fn
    fn["page functions: args -> Node"] --> site["Site: path -> Page"]
    site -->|"Site -> Site: indexes, tag pages, feed"| site
    site -->|build| built["Built: path -> rendered tree or bytes"]
    built -->|"Built -> Built: rewrites, link check, fingerprinting, sitemap"| built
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
Transforms run at both stages, as ordinary functions,
and which stage one belongs to depends on what it reads.

**`Site -> Site` transforms** read declarations and add pages.
An index, tag pages, pagination, a feed, and redirects all depend
on other pages' *arguments* (the posts) rather than on their output,
so they run before anything renders,
and the pages they add are cached by their arguments like any other.
A transform finds its inputs with `site.select(post_page)`,
which returns the pages rendered by that function, typed as `Page[Post]`,
so the query is checked by the type checker
rather than being a string match on a frontmatter field.

**`Built -> Built` transforms** read rendered trees:

- **Rewriting** applies a function from element to element to every element
  of every page: mermaid blocks, external-link attributes, resolving cross-references.
- **Link checking** walks every `a[href]`, `img[src]`, and `link[href]`
  and fails the build when an internal target is not a key.
  Walking the tree instead of re-parsing rendered HTML is the
  optionality `without-html` charges its build cost for.
- **Fingerprinting** renames an asset to a content-hashed name
  and rewrites every reference to it with `with_attributes`.
- **A sitemap** lists every output, so it is recovered from the build
  instead of being maintained beside it.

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

### Indexes, tags, and pagination are transforms on the site

```python
from itertools import batched


def posts(content: Path) -> Site:
    return Site.of(Page.of(post_path(p), post_page, p) for p in map(load_post, content.glob("posts/*.md")))


def newest_first(site: Site) -> tuple[Post, ...]:
    found = (page.args[0] for page in site.select(post_page))  # Page[Post], so this is a Post
    return tuple(sorted(found, key=lambda p: p.published, reverse=True))


def with_tag_pages(site: Site) -> Site:
    all_posts = newest_first(site)
    tags = {tag: tuple(p for p in all_posts if tag in p.tags) for tag in sorted({t for p in all_posts for t in p.tags})}
    return site.with_pages(
        [
            *(Page.of(f"/tags/{tag}/", tag_page, tag, tagged) for tag, tagged in tags.items()),
            Page.of("/tags/", tag_index, tuple(tags)),
        ]
    )


def with_index(site: Site, per_page: int) -> Site:
    chunks = tuple(batched(newest_first(site), per_page))
    return site.with_pages(Page.of(index_path(n), index_page, chunk, n, len(chunks)) for n, chunk in enumerate(chunks))
```

`Site.of` and `with_pages` raise on two pages with the same path,
so a transform cannot silently replace a page another one added.
Each transform reads posts out of the site it was handed,
which is why the order is the author's to choose:
`with_index` run before `with_tag_pages` would see the same posts,
and one run after a transform that adds drafts would see those too.
The arguments double as the dependency record:
editing one post changes its own page, its tag pages, and the index page it is on,
and leaves every other post's page equal to the last build's.

A library could ship a generic `paginate(site, select=post_page, per_page=10, ...)`,
and it would be the same kind of function as `with_index`,
not an extension point.
Whether one earns its place waits for a second site that wants it.

### Static files and a feed

```python
from without_site import File, copy_tree


def with_feed(site: Site, limit: int) -> Site:
    return site.with_pages([File.of("/feed.xml", "application/atom+xml", atom_feed, newest_first(site)[:limit])])


site = site.with_pages(copy_tree(Path("static"), "/"))  # one File per file, carrying its bytes
site = with_feed(site, limit=20)
```

`copy_tree` reads each file's bytes when the site is declared
and makes them the `File`'s argument,
because an argument that is only a `Path` would let the file change
without the page's cache key changing.
The feed depends on the posts, not on any rendered page,
so it is a `Site -> Site` transform;
a sitemap lists every *output*, so it is a `Built -> Built` transform, below.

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


def finish(built: Built) -> Built:
    built = rewrite(built, mermaid)  # every element of every page, bottom-up
    built = rewrite(built, external_links)
    built = fingerprint(built, "/style.css")  # -> /style.3f9a1c.css, every href and src rewritten
    built = with_sitemap(built, base="https://example.com")
    return check_links(built)  # raises naming every internal href, src, or #fragment that does not resolve
```

Where a framework would offer a `page_content` event,
this offers a function from element to element and a call to `rewrite`.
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


def declare() -> Site:
    site = posts(Path("content")).with_pages(copy_tree(Path("static"), "/"))
    return with_feed(with_index(with_tag_pages(site), per_page=10), limit=20)


asyncio.run(develop(declare, finish, watch=[Path("content"), Path("static")], port=8123))
```

`develop` calls `declare` again when a watched file changes,
builds with `previous=` the last build so unchanged pages are not re-rendered,
passes the result through `finish`,
writes it, serves it through `inventory` and `serve_asset`,
and pushes a reload over SSE.
A change to a `.py` file restarts the process,
since a function's code is not part of a page's cache key.
The dev server takes the author's two pipeline halves as arguments
rather than offering events to attach them to,
so it runs the same steps in the same order as the production build.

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
- **No hooks, events, or plugin registry.**
  The author writes the build, so every step is a function the author calls;
  see [No hooks](#no-hooks-the-author-writes-the-build).
- **No theme system.** A theme is a layout function and a stylesheet.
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
- **Holding the whole build in memory.**
  A probe of 200 markdown-shaped pages (about 300 elements each)
  measured 155 bytes per element, 47 kB per page,
  about 8x the rendered HTML; real prose, with longer text runs, is probably lower.
  That puts this repository's docs at under 10 MB and a 1,000-post blog near 50 MB,
  and only a site in the tens of thousands of pages at hundreds of MB.
  Trees are immutable, so a cached layout or navigation subtree is held once
  and referenced by every page,
  and a post's body is the same object in the `Site` and in the `Built`.
  If memory ever binds, `build` can stream:
  fold per-page rewrites into each page's render,
  write each page and drop its tree,
  and keep only what whole-site transforms need
  (each page's path, outgoing links, and anchor ids for link checking).
  Fingerprinting is the exception, since it rewrites references across pages.
  Keeping that option open costs one constraint now:
  `Built`'s public interface is a read-only mapping,
  never a promise that it is a dict of trees.
- **Build speed.**
  No measurement exists yet. Rendering is cheap per
  [`just bench-render`](../docs/without-html/index.md#what-it-costs);
  markdown parsing is probably the larger cost, and that is unmeasured.
  Incremental builds wait for a site large enough to need them.

## First slice

Markdown to a written directory, end to end, for one small site.

- [ ] `Page`, `Site`, `Site.select`, `Site.with_pages`, and `build`, with tests on the pure core
- [ ] `write(built, directory)` with the URL-to-file mapping as an argument
- [ ] A markdown-to-`Node` converter over one parser, with frontmatter into a caller's type
- [ ] `rewrite` and link checking as `Built -> Built` transforms
- [ ] An `integration` example site: posts, with its index and tag pages as `Site -> Site` transforms it defines itself
- [ ] Serving the build through `inventory` and `serve_asset`
- [ ] A dev loop that rebuilds on file change
