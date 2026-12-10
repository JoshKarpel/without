# Static sites from `without-html` trees
Artifact: https://claude.ai/code/artifact/ff55c795-ea1b-427f-bc85-40dfccfb9469

A static site generator for the `without` family,
built so that the HTML tree is the interface and every source of content
(markdown, Python modules, data files) is a function that produces one.
This plan covers the shape of the core, the markdown converter it pairs with,
the first two consumers, and the first slice to build.
It does not yet cover a search interface in the browser, theming, or deployment.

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

The same shape recurs one stage later, as marker text in HTML.
A cross-reference cannot be resolved while one page is being converted,
so [mkdocs-autorefs](https://github.com/mkdocstrings/autorefs) writes it into the page
as an `<autoref>` placeholder tag,
and after every page is rendered its `on_env` hook finds the placeholders again
with a regular expression over the HTML
([`AUTOREF_RE`](https://github.com/mkdocstrings/autorefs/blob/73c897a0d486d84d54b460b86f9a0a3d435f62f8/src/mkdocs_autorefs/_internal/references.py#L46),
[`on_env`](https://github.com/mkdocstrings/autorefs/blob/73c897a0d486d84d54b460b86f9a0a3d435f62f8/src/mkdocs_autorefs/_internal/plugin.py#L243)).
The information existed at conversion time;
the architecture had nowhere to act on it, so it was written down as text and parsed back.

Inverting that is the whole design.
The page is a `without_html` tree,
and markdown is one leaf converter among several,
called by whoever happens to hold a markdown string:
a blog post's body, a guide, or a docstring inside an API reference page.
A docs generator reads Python and emits trees directly,
and never writes markdown only so that something else can parse it back.
The converter itself takes a function per markdown node type,
so a cross-reference, a mermaid block, or an embedded API entry
becomes the right HTML at the moment it is parsed,
and nothing has to find it again afterwards.

## No hooks: the author writes the build

The second inversion matters as much as the first.
mkdocs owns the build's main loop and lets code in only at the points it chose,
as hooks and plugin events (`on_files`, `on_page_markdown`, `on_env`, `on_post_build`, and the rest).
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
site = site.with_pages([STYLE, *copy_tree(Path("static"), "/")])
site = with_tag_pages(site)
site = with_index(site, per_page=10)
site = with_feed(site, limit=20)

built = build(site)
built = with_search_index(built)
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

The markdown converter's per-node functions are the one place something is called back,
and they are arguments rather than hooks:
the author builds a converter by passing a mapping,
calls it wherever they hold markdown,
and can hold two converters with different mappings at once.
Nothing is registered anywhere a third party could reach.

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
    md["markdown, through per-node functions"] --> fn
    py[Python modules] --> fn
    data[data files] --> fn
    fn["page functions: args -> Node"] --> site["Site: path -> Page"]
    site -->|"Site -> Site: indexes, tag pages, feed"| site
    site -->|build| built["Built: path -> rendered tree or bytes"]
    built -->|"Built -> Built: search index, sitemap, link check"| built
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

A `File` is the same shape for every other output: a path and a function returning `bytes`.
Any file is fair game (a feed, an SVG, a PNG social card, a PDF, a JavaScript bundle),
and how the bytes are made is the author's business:
`xml.etree.ElementTree` for a feed, Pillow for an image, `esbuild` run as a subprocess for a bundle.
The core has no mode or helper per format, and `without-html` stays HTML.
A `File` carries no media type.
The path's extension already names it,
which is how every static host decides the `content-type`
and how `without-asgi`'s `inventory` does (`guessed_type(path, ...)`),
so a separate field would be a second copy of the same fact that could disagree with the first.
`File.of` refuses a path whose extension names no media type,
so a file that would be served as `application/octet-stream` fails where it is declared.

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
  That waits for the first slice's benchmark (see [Future work](#future-work)),
  but the `Page` shape is what keeps it available.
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
Docstrings are code by this rule,
so a page that embeds API documentation read from a module at render time
is correct without the module in its arguments.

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

**`Built -> Built` transforms** read rendered trees,
and they are the right tool only where looking across the build is the point:

- **A search index** extracts each page's title, headings, and text into a `search.json`.
  What goes in it is only known by reading every page.
- **Link checking** walks every `a[href]`, `img[src]`, and `link[href]`
  and fails the build when an internal target or `#fragment` does not resolve.
  Walking the tree instead of re-parsing rendered HTML is the
  optionality `without-html` charges its build cost for.
- **A sitemap** lists every output, so it is recovered from the build
  instead of being maintained beside it.

### Insert where you know; search only when searching is the point

A tree transform that searches the built pages and replaces what it finds
has to rediscover something that was known when that part of the page was made.
So each piece of HTML is produced at the earliest point where the right answer is known:

- **During markdown conversion**, by the function for that node type:
  heading anchors and classes, attributes on external links,
  mermaid blocks, `py:` cross-references, and embedded API entries.
- **When the site is declared**, as a value the page holds:
  a fingerprinted stylesheet's URL is computed from the `File`'s bytes,
  and the layout links to `STYLE.path`
  the way a `without-web` handler links to a route with `url_for`.
- **After the build**, only for what needs every page:
  the search index, the sitemap, and the link check.

The library ships no whole-site element rewrite for this reason:
every example that wanted one turned out to know its answer earlier.
One waits for a case that genuinely has to search first.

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

## Packages

Two new packages, neither of which imports the other:

```text
without-html  <──  without-markdown  (+ markdown-it-py, mdit-py-plugins)
     ^                   ^
     │                   │
without-site  <──  a docs generator, a blog, a without-web app
```

- **`without-markdown`** turns markdown into `without_html` trees.
  It is useful well beyond static sites:
  a `without-web` app rendering a README, a changelog,
  or a visitor's comment needs exactly the same converter,
  with the same per-node functions to restyle it,
  and with raw HTML escaped rather than passed through.
- **`without-site`**
  holds `Page`, `File`, `Site`, `build`, the transforms, `write`, and the dev server.
  It never sees markdown: its contract is a function that returns a tree.

The name follows the rule that a package is named for its contents.
Every symbol in it takes or returns a `Site` or something built from one,
the way `without-html` and `without-dag` are named for the values they hold,
and that gives a membership rule a symbol can be argued out of:
it belongs when its signature mentions `Site`, `Page`, `File`, or `Built`.
The alternatives each fail the rule.
`without-ssg` is an abbreviation naming the kind of tool rather than its contents,
and "generator" is the framing this plan argues against,
since the author's script does the generating.
`without-static` describes how a site is served rather than what the package holds,
collides with `without-web`'s `static_files` and `without-asgi`'s asset inventory,
and fits the dev server and live reload least of all.
`without-pages` names one value instead of the whole, and reads as GitHub Pages.
What `without-site` costs is breadth:
a reader could expect a website framework overlapping `without-web`,
which the guide's first sentence (a site as a value: declare it, build it, write it) has to settle.

The core does not depend on `without-markdown`.
A site built from Python alone, such as an API reference with no prose,
would otherwise install a markdown parser it never calls,
and the markdown converter would sit in the core with a standing
a future converter (reStructuredText, notebooks) could not share.
The author, or a docs generator, depends on both
and joins them in their own code,
the way `without-html` and `without-asgi` meet only through `html_content` in an application.

`without-markdown` takes markdown-it-py as a hard dependency.
Real alternatives exist, but a converter is written against one parser's token stream,
so choosing the parser *is* choosing the converter,
and inside a package whose job is markdown-it tokens to trees
the dependency decides nothing.
A different parser would be a sibling package producing the same trees.
The configured `MarkdownIt` instance remains an argument,
so which syntax extensions are enabled stays the caller's choice.
[counterweight's markdown support](https://github.com/JoshKarpel/counterweight/pull/414)
is the precedent: markdown-it-py with `mdit-py-plugins`' GFM and math plugins,
parsed into a `SyntaxTreeNode` tree and walked by plain functions into an element tree.

## Sources are leaf converters

### Markdown

The converter parses with markdown-it into a `SyntaxTreeNode` tree
and converts it bottom-up.
Each node's children are converted first,
then the function for the node's type (`heading`, `link`, `fence`, `alert`, ...)
receives the node and its converted children and returns the node's HTML:

```python
type Renderer = Callable[[SyntaxTreeNode, tuple[Child, ...]], Node]

RENDERERS: Mapping[str, Renderer]  # read-only defaults, one per node type


def converter(renderers: Mapping[str, Renderer] = RENDERERS, parser: MarkdownIt = GFM) -> Callable[[str], Document]: ...


@dataclass(frozen=True)
class Document:
    front_matter: str | None
    body: tuple[Child, ...]
```

The output is a `Node` tree, not `Markup`:
`Markup` is easier to produce but opaque,
and the search index and link check read the structure.
`body` is a tuple, so a value holding it stays hashable and can be a page's argument.

The decisions the mapping settles:

- **Changing how a node renders is a dictionary merge.**
  `{**RENDERERS, "table": lambda node, children: table(cls="striped", children=children)}`
  restyles every table.
  The defaults are exposed so a function can delegate to one
  for the cases it does not handle.
- **A node type with no function raises**, naming the type.
  Enabling a parser plugin is the author's act,
  so a node the mapping does not cover is a bug in code the author owns,
  and the fix (add a function) is in the message.
- **Raw HTML is escaped by default.**
  The default functions for `html_block` and `html_inline` render the source as text,
  and `RAW_HTML` holds the pair that passes it through verbatim,
  for content the site's author wrote: `{**RENDERERS, **RAW_HTML}`.
  The two failures are not symmetric.
  An author whose HTML shows up escaped sees it on the first page they open;
  an app that renders a visitor's comment verbatim has an injection hole
  that nothing reports.
  An app that shows both holds two converters,
  one with `RAW_HTML` for the posts its author wrote and the default for visitors' comments,
  so trust is decided by which converter a call site uses
  rather than by a flag threaded through one of them.
  markdown-it already refuses `javascript:` URLs as link targets.
- **Front matter is returned, not interpreted.**
  The GFM plugin's front matter support yields the raw text between `---` fences,
  and the caller parses it into its own type
  (TOML through `tomllib` adds no dependency; YAML is a caller's choice),
  with no defaults, since it is inbound data.

### Python

An API reference generator reads modules and emits trees directly:
a signature becomes elements, not a markdown code fence,
and a docstring goes through the markdown converter as a leaf.
A cross-reference in a docstring or a guide is an ordinary markdown link with a `py:` target
(``[`Node`](py:without_html.Node)``),
and the `link` function rewrites it to the page and anchor that documents the name
while converting.
An entry is embedded in a guide with a fenced block whose info string is `api`,
which the `fence` function replaces with the entry's tree;
on GitHub the same block degrades to a code block naming the object.
The link check then proves every resolved link and anchor exists.
No docstring in the repository uses mkdocstrings' `[text][dotted.name]` form yet,
so choosing a different syntax migrates nothing.
Whether to import modules and use `inspect`,
or read them statically with [griffe](https://github.com/mkdocstrings/griffe)
(which mkdocstrings uses), is open.

## What a user writes

Sketches of the code a site's author writes for common effects.
`without_html` and markdown-it-py names are real;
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

### A layout is a function, and an asset is a value

```python
from without_site import hashed_file

STYLE = hashed_file("/style.css", Path("style.css").read_bytes())  # served at /style.3f9a1c.css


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
                        link(attrs={"rel": "stylesheet", "href": STYLE.path}),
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
The stylesheet's fingerprinted URL is known from its bytes when `STYLE` is made,
so the layout writes the final URL directly
instead of a later pass searching every page for `/style.css`;
if `STYLE` is never added to the site, the link check fails.

### Markdown, restyled where it is converted

```python
import re

from markdown_it.tree import SyntaxTreeNode
from without_html import Child, a, element, pre, table
from without_markdown import RAW_HTML, RENDERERS, converter


def slug(node: SyntaxTreeNode) -> str:
    text = "".join(n.content for n in node.walk() if n.type == "text")
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def heading(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    return element(node.tag, cls="title", attrs={"id": slug(node)}, children=children)


def link(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    href = str(node.attrs["href"])
    external = href.startswith(("http://", "https://"))
    return a(attrs={"href": href, "rel": "noopener" if external else None}, children=children)


def fence(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    if node.info == "mermaid":
        return pre(cls="mermaid", children=node.content)
    return RENDERERS["fence"](node, children)


convert = converter(
    {
        **RENDERERS,
        **RAW_HTML,  # this site's markdown is written by its author
        "heading": heading,
        "link": link,
        "fence": fence,
        "table": lambda node, children: table(cls="striped", children=children),
    }
)
```

Each of these is decided once, at the node it concerns.
A heading gets its anchor while its text is in hand,
a mermaid fence becomes `<pre class="mermaid">` instead of a code block
that something would later have to find,
and `rel="noopener"` is set on the links that need it as they are made
(`None` drops the attribute from the rest).

### Posts with front matter

```python
import tomllib
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Post:
    slug: str
    title: str
    published: date
    tags: tuple[str, ...]
    body: tuple[Child, ...]


def load_post(path: Path) -> Post:
    document = convert(path.read_text())
    meta = tomllib.loads(document.front_matter or "")  # a missing key raises; use pydantic or msgspec for real parsing
    return Post(path.stem, meta["title"], meta["published"], tuple(meta["tags"]), document.body)


def post_path(post: Post) -> str:
    return f"/posts/{post.slug}/"


def post_page(post: Post) -> Node:
    published = time(attrs={"datetime": post.published.isoformat()}, children=post.published.strftime("%B %d, %Y"))
    return layout(post.title, article(children=[h1(children=post.title), published, *post.body]))
```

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

### Static files, a feed, and any other file

```python
from xml.etree import ElementTree

from without_html import render, svg
from without_site import File, copy_tree


def atom_feed(posts: tuple[Post, ...]) -> bytes:
    feed = ElementTree.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    ...  # one <entry> per post
    return ElementTree.tostring(feed, encoding="utf-8", xml_declaration=True)


def social_card(title: str) -> bytes: ...  # draws the title onto a PNG with Pillow


def bundle(sources: tuple[tuple[str, bytes], ...]) -> bytes: ...  # runs esbuild over the sources' bytes


def logo() -> bytes:
    return render(svg(attrs={"xmlns": "http://www.w3.org/2000/svg", "viewBox": "0 0 24 24"}, children=[...])).encode()


def with_feed(site: Site, limit: int) -> Site:
    return site.with_pages([File.of("/feed.xml", atom_feed, newest_first(site)[:limit])])


def with_social_cards(site: Site) -> Site:
    return site.with_pages(File.of(f"/cards/{p.slug}.png", social_card, p.title) for p in newest_first(site))


scripts = tuple((path.name, path.read_bytes()) for path in sorted(Path("scripts").glob("*.ts")))
site = site.with_pages([STYLE, File.of("/logo.svg", logo), File.of("/app.js", bundle, scripts)])
site = site.with_pages(copy_tree(Path("static"), "/"))  # one File per file, carrying its bytes
site = with_social_cards(with_feed(site, limit=20))
```

Each format is made by whatever makes it best, inside an ordinary function:
the stdlib for XML, an imaging library for the PNG,
a bundler for the JavaScript, and `without-html` for the SVG,
since an SVG is markup it already builds.
A function that shells out to `esbuild` is doing I/O,
which is fine as long as the effect completes inside the call
and everything it reads is in its arguments.
`copy_tree` and the `scripts` tuple read each file's bytes when the site is declared
for the same reason:
an argument that is only a `Path` would let the file change
without the page's cache key changing.
The feed and the cards depend on the posts, not on any rendered page,
so they are `Site -> Site` transforms.

### Injecting a function's documentation

A guide embeds an entry the way mkdocstrings' `::: name` does,
with a fenced block GitHub still shows sensibly:

````markdown
Build a tree, then turn it into a string with [`render`](py:without_html.render):

```api
without_html.render
```
````

The guide's converter handles both the `api` fence and the `py:` link while parsing:

```python
import importlib
import inspect

from without_html import code, h3, section


def resolve(dotted: str) -> object:
    module, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(module), name)


def api_url(dotted: str) -> str:
    package = dotted.partition(".")[0]
    return f"/{package}/reference/#{dotted}"


def api_entry(dotted: str) -> Node:
    target = resolve(dotted)
    name = dotted.rpartition(".")[2]
    return section(
        cls="api",
        attrs={"id": dotted},
        children=[
            h3(children=code(children=f"{name}{inspect.signature(target)}")),
            *docs(inspect.getdoc(target) or "").body,
        ],
    )


def fence(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    match node.info:
        case "api":
            return api_entry(node.content.strip())
        case "mermaid":
            return pre(cls="mermaid", children=node.content)
        case _:
            return RENDERERS["fence"](node, children)


def link(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    href = str(node.attrs["href"])
    if href.startswith("py:"):
        href = api_url(href.removeprefix("py:"))
    return a(attrs={"href": href}, children=children)


docs = converter({**RENDERERS, **RAW_HTML, "fence": fence, "link": link})


def reference_page(package: str) -> Node:
    module = importlib.import_module(package)
    return layout(
        f"{package} reference", [h1(children=package), *(api_entry(f"{package}.{n}") for n in module.__all__)]
    )


def guide_page(source: str) -> Node:
    return layout("Guide", docs(source).body)
```

A docstring goes through the same `docs` converter as the guide around it,
so a `py:` link inside a docstring resolves the same way,
and an `api` fence inside one would nest an entry.
`api_entry` refers to `docs`, which is built from `fence`, which calls `api_entry`;
that is ordinary late binding, since nothing is converted until `docs` exists.
A name that does not import fails at `resolve`, during the build,
and a `py:` link to a name with no entry on its reference page
fails the link check's `#fragment` test.
A guide's page arguments are its markdown source:
the module it documents is read while rendering,
which the cache allows because a change to Python code restarts the dev process.

### Searching the built site: a search index

```python
import json

from without_html import attribute, elements, text_of
from without_site import Built


def search_entry(path: str, tree: Node) -> dict[str, object]:
    found = tuple(elements(tree))  # every element, depth first
    return {
        "url": path,
        "title": next(text_of(e) for e in found if e.tag == "h1"),
        "headings": [{"id": attribute(e, "id"), "text": text_of(e)} for e in found if e.tag in ("h2", "h3")],
        "text": " ".join(text_of(e) for e in found if e.tag == "main"),
    }


def with_search_index(built: Built) -> Built:
    entries = [search_entry(path, tree) for path, tree in built.pages()]
    return built.with_file("/search.json", json.dumps(entries).encode())
```

This is the case a tree transform is for:
what belongs in the index is found by reading every page,
so there is no earlier point that knew it.
Which client-side library searches `search.json` is the site's choice.

### Checking and writing

```python
from without_site import check_links, directory_index, html_suffix, with_sitemap

built = with_sitemap(built, base="https://example.com")
built = check_links(built)  # raises naming every internal href, src, or #fragment that does not resolve

write(built, Path("public"), file_for=directory_index)  # /posts/a/ -> posts/a/index.html
write(built, Path("public"), file_for=html_suffix)  # /posts/a/ -> posts/a.html
```

### A dev server

```python
import asyncio

from without_site.dev import develop


def declare() -> Site:
    site = posts(Path("content")).with_pages([STYLE, *copy_tree(Path("static"), "/")])
    return with_feed(with_index(with_tag_pages(site), per_page=10), limit=20)


def finish(built: Built) -> Built:
    return check_links(with_sitemap(with_search_index(built), base="https://example.com"))


asyncio.run(develop(declare, finish, watch=[Path("content"), Path("static")], port=8123))
```

`develop` calls `declare` again when a watched file changes,
builds the site (with `previous=` the last build, once incremental builds exist),
passes the result through `finish`,
writes it, serves it through `inventory` and `serve_asset`,
and pushes a reload over SSE.
A change to a `.py` file restarts the process,
since a function's code is not part of a page's cache key.
The dev server takes the author's two pipeline halves as arguments
rather than offering events to attach them to,
so it runs the same steps in the same order as the production build.

### Markdown in a `without-web` app

```python
from functools import lru_cache

from without_asgi import Response, html_content
from without_html import render
from without_markdown import converter
from without_web import get

comments = converter()  # defaults: a visitor's raw HTML renders as escaped text


@lru_cache(maxsize=10_000)
def comment_body(source: str) -> tuple[Child, ...]:
    return comments(source).body


@get(t"/posts/{pid}", pid)
async def show_post(state, post_id: int):
    post = await state.posts.get(post_id)
    replies = [article(cls="comment", children=comment_body(c.body)) for c in post.comments]
    return Response.from_content(200, html_content(render(layout(post.title, [*post.body, *replies]))))
```

No static site is involved: the converter is a value library like `without-html`.
Caching on the source text is the component-boundary caching
the `without-html` guide recommends, keyed on what the tree is built from.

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
- **No whole-site element rewrite.**
  Each piece of HTML is made where its answer is known;
  see [Insert where you know](#insert-where-you-know-search-only-when-searching-is-the-point).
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

## Decisions

- **Any file, made by anything.**
  A `File` is a path and a function returning bytes, with the media type read from the extension;
  see [A page is a function and its arguments](#a-page-is-a-function-and-its-arguments).
  `without-html` gains no XML mode:
  it refuses `element("link")`, since `link` is an HTML void element,
  and both Atom and RSS need a `link` element,
  so feeds come from `xml.etree.ElementTree` like any other format from its own library.
- **Pages are keyed by URL strings.**
  A page links to another by holding the value that carries its path
  (`STYLE.path`, `post_path(post)`),
  which is what `url_for` gives a `without-web` handler, without routes or a `without-web` dependency.
  The link check proves every internal link resolves.
- **The dev server is an optional extra, `without-site[dev]`.**
  It passes the package's membership rule (it takes the author's `declare` and `finish`),
  but it needs `without-asgi` and `without-streams`,
  while the rest of the package needs only `without-html`.
  It becomes a package of its own only if it grows into one.
- **Reading a tree is `without-html`'s job.**
  The search index and link check need `elements(node)`, `attribute(element, name)`, and `text_of(node)`,
  and only `without-html` knows the stored form they have to read:
  attribute values are escaped when an element is built,
  while text children are kept raw and escaped when rendered.
  `dict(element.attributes)["href"]` therefore returns `&amp;` where the link has `&`,
  so an unescaping `attribute` has to live beside the code that escaped it.
  Reading is not the transforming the without-html guide leaves to the layers above.
- **The API reference generator starts as code in this repository's docs build**,
  in the place `docs/hooks.py` holds today,
  and becomes a package depending on `without-site` and `without-markdown`
  when a second project wants it.
- **The whole build is held in memory.**
  A probe of 200 markdown-shaped pages (about 300 elements each)
  measured 155 bytes per element, 47 kB per page,
  about 8x the rendered HTML; real prose, with longer text runs, is probably lower.
  That puts this repository's docs at under 10 MB and a 1,000-post blog near 50 MB,
  and only a site in the tens of thousands of pages at hundreds of MB.
  Trees are immutable, so a cached layout or navigation subtree is held once
  and referenced by every page,
  and a post's body is the same object in the `Site` and in the `Built`.
  So `build` is eager, and the one constraint that keeps a streaming build possible later
  is that `Built`'s public interface is a read-only mapping,
  never a promise that it is a dict of trees.
- **Build speed is measured in the first slice, before anything is optimized.**
  Rendering is cheap per
  [`just bench-render`](../docs/without-html/index.md#what-it-costs),
  and markdown parsing is probably the larger cost, but neither is measured on a site.
  A benchmark of the example site times markdown conversion, declaring, building, and writing
  separately, and incremental builds wait for its numbers.

## Future work

Deferred until a consumer or a measurement asks for them:

- **Incremental builds** through `build(site, previous=built)`,
  once the benchmark shows a full rebuild is too slow for the dev loop.
- **A streaming build**, if memory ever binds:
  write each page and drop its tree,
  keeping only what the whole-build transforms need
  (each page's path, outgoing links, anchor ids, and search entry).
- **Freezing a `without-web` app**:
  driving it through `asgi_client` and collecting responses into a `Built`,
  a second source for the same value.
  It depends on `without-http`, so it would not live in `without-site`.
- **A generic `paginate`**, once a second site wants one.
- **Serving from memory**, by teaching `without-asgi`'s `Asset` to hold bytes,
  if writing the dev build to disk shows up as a cost.

## Open questions

- **How the API reference reads Python:**
  importing modules and using `inspect`,
  or reading them statically with [griffe](https://github.com/mkdocstrings/griffe).

## First slice

Markdown to a written directory, end to end, for one small site.

- [ ] `without-html`: `elements`, `attribute`, and `text_of` for reading a tree
- [ ] `without-markdown`: a converter over markdown-it-py with per-node functions,
  escaped raw HTML by default, and front matter returned as text
- [ ] `Page`, `File`, `Site`, `Site.select`, `Site.with_pages`, and `build`, with tests on the pure core
- [ ] `write(built, directory)` with the URL-to-file mapping as an argument
- [ ] Link checking as a `Built -> Built` transform
- [ ] An `integration` example site: posts, with its index and tag pages as `Site -> Site` transforms it defines itself
- [ ] A benchmark of the example site, timing conversion, declaring, building, and writing separately
- [ ] Serving the build through `inventory` and `serve_asset`
- [ ] A dev loop that rebuilds on file change, shipped as the `without-site[dev]` extra
