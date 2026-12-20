# Static sites from `without-html` trees
Artifact: https://claude.ai/code/artifact/ff55c795-ea1b-427f-bc85-40dfccfb9469

The parts a static site generator is built from, for the `without` family,
rather than another generator.
mkdocs fuses reading markdown, rendering it into a theme, checking links,
writing a sitemap, and serving with live reload into one program,
which calls the author's code only at the points it chose.
Here each of those is a function the author's own script calls,
so writing your own mkdocs is assembling the parts you need
and replacing the ones you don't:
the [stack of thin layers](../PHILOSOPHY.md#layers-you-can-descend-remix-and-replace)
the `without` packages are built as, applied to static sites.
A site is a mapping from URL paths to bytes that the author's code returns,
and the library is a set of functions over such mappings:
writing one to disk, serving it with live reload, checking its links,
telling its host how to serve it,
and turning markdown into `without_html` trees on the way.
This plan covers that shape, the markdown converter it pairs with,
the first two consumers, and the first slices to build.
It does not yet cover a search interface in the browser or theming,
and covers deployment only as far as the files a host reads:
uploading the site is the script's.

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

Inverting that is the first half of the design.
A page is a `without_html` tree,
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

The second half matters as much.
mkdocs owns the build's main loop and lets code in only at the points it chose,
as hooks and plugin events
(`on_files`, `on_page_markdown`, `on_env`, `on_post_build`, and the rest).
This repository's `docs/hooks.py` adds its generated pages by implementing `on_files`,
because that is the event that happens to run at the right moment.
An index page, a tag page, or a feed is then a plugin,
written against the framework's event order and switched on in its YAML.

Here the author writes the main loop, and the library holds no site value at all.
The site is a function the author writes, returning paths and bytes:

```python
def site() -> dict[str, bytes]:
    # parse: inputs into typed data
    posts = [parse_post(path.stem, path.read_text()) for path in sorted(Path("content/posts").glob("*.md"))]
    style = hashed("/style.css", Path("style.css").read_bytes())

    # build: typed data into rich values
    pages = disjoint(
        {post_path(post.slug): build_post(post, style.path) for post in posts},
        build_index(posts, per_page=10, style=style.path),
        build_tag_pages(posts, style.path),
    )
    feed = build_feed(newest_first(posts)[:20])

    # encode: rich values into bytes
    files = disjoint(
        {path: html_document(tree) for path, tree in pages.items()},
        {"/feed.xml": ElementTree.tostring(feed, encoding="utf-8", xml_declaration=True)},
        {"/search.json": json.dumps(search_index(pages)).encode()},
        {style.path: style.content},
    )
    check_links(pages, known=files.keys())
    return with_precompressed(files)  # .br, .zst, and .gz copies, as inventory names them


write(site(), Path("public"))
```

An index generator is not a plugin.
It is a function from posts to pages, called where the author wants it.
A function the library ships (`check_links`, `disjoint`, `with_precompressed`)
has exactly the standing of one the author writes (`build_tag_pages`):
neither registers anything,
and either can be dropped, reordered, or replaced by editing one line.
That is the test for anything proposed for the library:
it is a function the author calls, never a point the library calls out of.

The markdown converter's per-node functions are the one place something is called back,
and they are an argument rather than a hook:
the author builds a converter and passes it around,
and can hold two with different contents at once.
Nothing is registered anywhere a third party could reach.

This is the [simple-not-easy](../PHILOSOPHY.md#the-tools-we-build-it-with) point
about who holds the continuation.
A build is at the rim: there is nothing above it but the author,
so the honest shape is a script.
Every structure that would let the library run the steps for the author
(a site container, a resource type, a dependency graph, an encoder table)
models something the script already says;
see [The library holds no site value](#the-library-holds-no-site-value).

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
Here the author's call order *is* the dataflow graph:
a value that depends on another is a variable used after it is assigned.
That costs Zensical's audience (a site's author has to write Python)
and buys a build whose order and data flow can be read in one function,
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
    subgraph script["the author's site() function"]
        inputs["markdown, Python modules, data files"] -->|parse| data["typed data: Post, module API"]
        data -->|build| values["rich values: Element trees, XML, images, dicts"]
        values -->|encode| files["Mapping[str, bytes]"]
    end
    files --> write["write(files, dir)"]
    files --> develop["develop(site): serve, watch, reload"]
```

### Parse, build, encode

The author's script falls into three phases.
They are a convention the guide teaches, not types the library defines:
nothing checks that a script has them,
and a site whose pages are written in Python, with no inputs to read, skips the first.

- **Parse** turns inputs into typed data:
  a markdown file into a `Post` with its front matter in typed fields
  and its body converted to a tree,
  a Python module into a description of its API.
  This is parse, don't validate at the build's boundary,
  so the later phases work with values that already hold their invariants.
- **Build** turns typed data into rich values:
  a `without_html` `Element` for a page,
  an `xml.etree.ElementTree.Element` for a feed,
  a Pillow `Image` for a social card,
  a `dict` for a search index.
  The author's functions for it are named for the phase (`build_post`, `build_feed`).
- **Encode** turns each rich value into bytes,
  by whichever function the author calls on it:
  `render` with a doctype for a page,
  `ElementTree.tostring` for XML, Pillow's `save` for an image, `json.dumps` for a dict.
  Two images made by different libraries are encoded by two different calls,
  and the type checker sees each call against the value it is given.

Checks that read the whole site, such as `check_links`, run once every path is known,
over the trees the script still holds.

### A site is a mapping from paths to bytes

That mapping is the whole contract between the author's script and the library's shells.
Keys are URL paths; a path ending in `/` is an HTML page.
A file carries no media type:
the path's extension already names it,
which is how every static host decides the `content-type`
and how `without-asgi`'s `inventory` does (`guessed_type(path, ...)`),
so a separate field would be a second copy of the same fact.

Paths are assigned from parsed data, before any page is built.
A link depends on its target's *path*, not on its target's value,
so posts that link to each other are not a cycle:
both paths come from front matter or filenames,
and both pages are built afterwards with the paths in hand.
The one dependency of a path on a value is a content-hashed path
(`/style.3f9a1c.css` depends on the stylesheet's bytes),
which only orders the script: compute the asset, then build the pages that link to it.
A real cycle would be two hashed files naming each other,
which no tool can build, since each hash would have to contain the other.

A link finds its target's path in one of two ways, and the author chooses per kind of link:

- **A pure function of an identifier the link already carries**,
  such as `post_path(slug)` for a `post:` link or `api_url(dotted)` for a `py:` link.
  A page then depends only on its own targets,
  and `check_links` proves the targets exist.
  The path cannot use data the link does not carry,
  so `/2026/12/slug/` from a front-matter date needs the other way.
- **A lookup in a table of paths** the script computes from every parsed post.
  Paths can then use any parsed field, and a missing target fails as the link is converted.
  Converting a post's body then needs the table,
  so the body stays as source in `Post` and is converted in the build phase.
  A page that takes the table depends on all of it,
  so a cache keyed on the table rebuilds every such page when any path changes.

### Duplicates and caching are the author's

Merging two dictionaries with `|` keeps the right-hand value for a shared key.
Sometimes that is the intent (a hand-written page replacing a generated one),
and sometimes it is a bug (two posts with the same slug).
`disjoint(*mappings)` merges and raises, naming each path that appears twice.
The author chooses per merge which one they mean,
rather than the library deciding for every merge.

Incremental builds are in-process caching.
`develop` keeps the author's process alive and calls `site()` again on each change,
so an `lru_cache` on a parse or build function survives between rebuilds:

```python
@lru_cache(maxsize=4096)
def parse_post(slug: str, source: str) -> Post: ...


@lru_cache(maxsize=4096)
def build_post(post: Post, style: str) -> Element: ...
```

Editing one post changes that post's `source`,
so only its `parse_post` and `build_post` calls miss,
and every other post comes back from the cache.
The [`without-html` caching guidance](../docs/without-html/index.md#caching-is-yours-not-this-layers)
already argues for caching at the component boundary,
keyed on arguments rather than on the tree,
because the key is small and a hit skips construction as well as rendering;
a build function is that boundary.
`build_post` bends that rule: its `Post` holds the converted body,
so every lookup hashes the post's tree and a hit compares it.
That is a walk rather than a construction, and the benchmark measures it;
if it shows up, `build_post` keys on the slug and source instead.
The rules are the ordinary rules of a cache:
a cached function's arguments must carry everything it reads
(`parse_post` takes the source text, not the path, so an edit is a different key),
and they must be hashable, which is why `Post` is a frozen dataclass
and why a table of paths passed to a cached function needs a hashable form.
A change to a function's code is not in any key,
so a code change needs a new process, which whatever runs the script starts.
The bound is the author's to choose.
An unbounded `functools.cache` keeps every version of every post
a long `develop` session has seen,
while an `lru_cache` lets the stale versions age out.
Its `maxsize` has to exceed the number of calls one rebuild makes:
a rebuild calls `build_post` once per post in the same order every time,
so a cache smaller than that evicts each entry just before it is needed again
and never hits.

The library ships no helper that caches a file's contents until it changes.
Rereading the sources is cheap next to parsing them:
across this repository's markdown, with the OS page cache warm,
reading every file took under a millisecond
and parsing it with markdown-it took a few hundred times as long,
and parsing is what `parse_post`'s cache skips.
A helper that checked modification times would save that millisecond
and add a way to be wrong, an edit that leaves the time unchanged,
which a cache keyed on content cannot miss.
The I/O that could matter is in copying large binary assets,
precompressing every file, and `develop` writing the whole site on each rebuild.
The benchmark measured those (see [What the benchmark measured](#what-the-benchmark-measured)):
precompression was most of a cold build,
and caching it on content (an `lru_cache` on each compress function,
so only bytes not seen before are compressed) took it to almost nothing on a rebuild.

### Insert where you know; search only when searching is the point

A tree transform that searches built pages and replaces what it finds
has to rediscover something that was known when that part of the page was built.
So each piece of HTML is produced at the earliest point where the right answer is known:

- **During markdown conversion**, by the function for that node type:
  heading anchors and classes, attributes on external links,
  mermaid blocks, `post:` and `py:` cross-references, and embedded API entries.
- **When an asset is computed**, as a value the script holds:
  a fingerprinted stylesheet's URL is computed from its bytes,
  and the page function takes `style.path`
  the way a `without-web` handler links to a route with `url_for`.
- **After the build**, only for what needs every page:
  the search index, the sitemap, and the link check.

The library ships no whole-site element rewrite for this reason:
every example that wants one knows its answer earlier.

### Shells

- **`write(files, directory)`** writes a tree of files and nothing else.
  The mapping from URL path to file path
  (`/posts/foo/` to `posts/foo/index.html`, or to `posts/foo.html`,
  with `/` going to `index.html` under either)
  depends on the host rather than on the script,
  so it is a `Layout` argument, which `check_links` takes too.
  It writes every path it is given.
  Refusing a path whose extension names no media type is a check the author calls,
  `check_media_types(files)`, like `check_links`,
  because some such files are deliberate:
  a host reads `/CNAME`, `/.nojekyll`, or `/_redirects` as configuration rather than serving it,
  and this repository's own `docs/CNAME` is one.
  The author checks the files a browser will fetch and leaves those out.
  It writes into a temporary directory and swaps it into place,
  so a failed build never leaves half a site behind.
  Since it replaces the directory wholesale,
  it refuses one that holds the working directory,
  the likeliest way to point it at a project by mistake.
- **`develop(site, watch=...)`** is the dev server.
  It calls `site()` in a worker thread (`asyncio.to_thread`),
  so serving and the reload stream keep running during a rebuild,
  and a build that raises leaves the last good site serving and reports the error.
  It writes each build to a directory of its own under a temporary directory,
  keeping the last two good ones so a request still reading the previous build is not cut short,
  and serves every file but the pages with `without-asgi`'s `inventory` and `serve_asset`,
  so it serves the bytes a deploy would,
  with the existing conditional, range, compression, and trailing-slash handling,
  and the precompressed copies `with_precompressed` wrote.
  `Asset` is backed by a file (`path: Path`), so this needs no change to `without-asgi`.
  Pages are served from memory instead,
  each with a script added before its closing `</body>` that listens for reloads,
  since the script is the dev server's and a deploy never writes it;
  that the page is served uncompressed and unrevalidated costs nothing locally.
  This is where the stream vocabulary earns its place:
  file changes are events, and the current site is a behavior the server samples
  (`without_streams.sample`).
  The watcher is a `Stream` of change batches over a set of roots,
  a thin wrapper over [watchfiles](https://github.com/samuelcolvin/watchfiles)' `awatch`:
  a config source over a mounted directory watches that one directory
  and reparses all of it on any change,
  while `develop` watches several roots and rebuilds on any change under them.
  The watcher is an argument with that default,
  so a test drives rebuilds without touching files.
  Restarting the process when its code changes is not `develop`'s:
  it is a job of its own, which the `watchfiles` command already does,
  and `develop` cannot know which code a build depends on,
  nor whether a `.py` file under its roots is code or content (a docs site's examples).
  Live reload is an SSE stream (`event_stream`) announcing each build by an id,
  and a failed build as a second event the page shows over itself.

## Packages

Two new packages, neither of which imports the other:

```text
without-html  <──  without-markdown  (+ markdown-it-py, mdit-py-plugins)
     ^                   ^
     │                   │
without-site  <──  a docs generator, a blog, a without-web app
     │
     └──>  without-asgi  (+ brotli; [dev] adds without-http, without-streams, watchfiles)
```

- **`without-markdown`** turns markdown into `without_html` trees.
  It is useful well beyond static sites:
  a `without-web` app rendering a README, a changelog,
  or a visitor's comment needs exactly the same converter,
  with the same per-node functions to restyle it,
  and with raw HTML escaped rather than passed through.
- **`without-site`** holds functions over a site as a path-keyed mapping of bytes
  (`write`, `develop`, `disjoint`, `hashed`, `read_tree`, `with_precompressed`, `check_media_types`)
  and over its pages as a path-keyed mapping of trees (`check_links`, `sitemap`).
  It never sees markdown.

The name follows the rule that a package is named for its contents,
and gives a membership rule a symbol can be argued out of:
a function belongs when its signature takes or returns a site,
meaning a mapping from URL paths to bytes or to trees.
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
which the guide's first sentence (a site is a mapping your script returns) has to settle.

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


def converter(
    renderers: Mapping[str, Renderer] = RENDERERS, parser: MarkdownIt | None = None
) -> Callable[[str], Document]: ...


@dataclass(frozen=True)
class Document:
    front_matter: str | None
    body: tuple[Child, ...]
```

The output is a `Node` tree, not `Markup`:
`Markup` is easier to produce but opaque,
and the search index and link check read the structure.
`body` is a tuple, so a value holding it stays hashable and can be a cached function's argument.
A function may return several children as a sequence,
and the converter flattens it one level into its parent's children,
the way `without-html`'s constructors flatten a `Node`;
an unflattened list left in a child position would raise when rendered.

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
- **The default parser is a factory, not a shared instance.**
  `gfm()` returns a new `MarkdownIt` with mdit-py-plugins' `gfm_plugin`
  (tables, strikethrough, autolinks, task lists, alerts, footnotes) and front matter,
  and `converter` builds one when given no `parser`.
  A `MarkdownIt` is mutable (`.enable()`, `.use()`, `options`),
  so one held at module level would let any caller change what every converter parses.
- **Nesting is bounded.**
  markdown-it caps block nesting but not inline emphasis,
  and thousands of `*` around a word overflow the recursion limit
  inside markdown-it-py's own `SyntaxTreeNode`.
  The converter checks depth on the flat token stream first
  and raises `ValueError` past `MAX_DEPTH`,
  which an app converting visitors' markdown can turn into a rejected submission.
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

from without_html import DOCTYPE, Element, body, h1, head, html, render, title
from without_site import write


def build_home() -> Element:
    return html(children=[head(children=title(children="Hello")), body(children=h1(children="Hello"))])


def html_document(page: Element) -> bytes:
    return render([DOCTYPE, page]).encode()


write({"/": html_document(build_home())}, Path("public"))
```

`html_document` is the author's encoder for pages, one line long.
A site that wants minified or pretty-printed HTML changes it in one place.

### A page is a function, and an asset is a value

```python
from without_site import hashed

style = hashed("/style.css", Path("style.css").read_bytes())  # style.path == "/style.3f9a1c0b7d2e.css"


def page(page_title: str, content: Node, style: str) -> Element:
    return html(
        attrs={"lang": "en"},
        children=[
            head(
                children=[
                    meta(attrs={"charset": "utf-8"}),
                    title(children=page_title),
                    link(attrs={"rel": "stylesheet", "href": style}),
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
    )
```

There is no `{% extends %}` or `{% block %}`:
a section with its own sidebar is another function that calls `page`.
The stylesheet's fingerprinted URL is known from its bytes once `style` is computed,
so `page` takes the final URL as an argument
instead of a later pass searching every page for `/style.css`;
if `style` is never added to the site's files, the link check fails.

### Markdown, restyled where it is converted

```python
import re

from markdown_it.tree import SyntaxTreeNode
from without_html import Child, a, element, pre, table
from without_markdown import RAW_HTML, RENDERERS, converter


def slug(node: SyntaxTreeNode) -> str:
    text = "".join(n.content for n in node.walk() if n.type in ("text", "code_inline"))
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def heading(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    return element(node.tag, cls="title", attrs={"id": slug(node)}, children=children)


def link(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    href = str(node.attrs["href"])
    if href.startswith("post:"):
        href = post_path(href.removeprefix("post:"))
    external = href.startswith(("http://", "https://"))
    return a(
        attrs={"href": href, "target": "_blank" if external else None, "rel": "noopener" if external else None},
        children=children,
    )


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
a `post:` link becomes the post's URL through the same `post_path` the post is written at,
a mermaid fence becomes `<pre class="mermaid">` instead of a code block
that something would later have to find,
and external links open in a new tab with `rel="noopener"` as they are made
(`None` drops both attributes from the rest).
Two headings with the same text get the same `id`;
a site that cares numbers repeats in its own `slug`.

### Posts with front matter

```python
import tomllib
from dataclasses import dataclass
from datetime import date
from functools import lru_cache


@dataclass(frozen=True)
class Post:
    slug: str
    title: str
    published: date
    tags: tuple[str, ...]
    body: tuple[Child, ...]


@lru_cache(maxsize=4096)
def parse_post(slug: str, source: str) -> Post:
    document = convert(source)
    meta = tomllib.loads(document.front_matter or "")  # a missing key raises; use pydantic or msgspec for real parsing
    return Post(slug, meta["title"], meta["published"], tuple(meta["tags"]), document.body)


def post_path(slug: str) -> str:
    return f"/posts/{slug}/"


@lru_cache(maxsize=4096)
def build_post(post: Post, style: str) -> Element:
    published = time(attrs={"datetime": post.published.isoformat()}, children=post.published.strftime("%B %d, %Y"))
    return page(post.title, article(children=[h1(children=post.title), published, *post.body]), style)
```

A path is an ordinary function of the slug,
so a `post:` link in another post computes the same URL this post is written at,
without either post needing the other to be parsed first.
`parse_post` takes the source text rather than the file's path,
so the cache key changes exactly when the file's content does.

### Indexes, tags, and pagination are functions of the posts

```python
from itertools import batched


def newest_first(posts: Iterable[Post]) -> tuple[Post, ...]:
    return tuple(sorted(posts, key=lambda p: p.published, reverse=True))


def build_tag_pages(posts: Sequence[Post], style: str) -> dict[str, Element]:
    tags = sorted({tag for post in posts for tag in post.tags})
    tagged = {tag: newest_first(p for p in posts if tag in p.tags) for tag in tags}
    return {
        **{f"/tags/{tag}/": build_tag_page(tag, found, style) for tag, found in tagged.items()},
        "/tags/": build_tag_index(tuple(tags), style),
    }


def build_index(posts: Sequence[Post], per_page: int, style: str) -> dict[str, Element]:
    chunks = tuple(batched(newest_first(posts), per_page))
    return {index_path(n): build_index_page(chunk, n, len(chunks), style) for n, chunk in enumerate(chunks)}
```

These take the posts the script already holds, typed as `Post`,
so there is nothing to look up by type or by a front matter field.
Drafts, a second collection, or a filtered view are list comprehensions in the script.
A library could ship a generic `paginate`,
and it would be the same kind of function as `build_index`;
whether one earns its place waits for a second site that wants it.

### A feed, an image, a bundle, and their bytes

```python
import io
from xml.etree import ElementTree

from PIL import Image
from without_html import render, svg
from without_site import AtomEntry, atom_feed, disjoint, read_tree


def build_feed(posts: Sequence[Post]) -> ElementTree.Element:
    entries = [AtomEntry(id=url(post), title=post.title, updated=post.updated, link=url(post)) for post in posts]
    return atom_feed(entries, feed_id=f"{BASE}/", title="A blog", updated=entries[0].updated, authors=["A. Author"])


def build_card(title: str) -> Image.Image: ...  # draws the title with Pillow


def build_logo() -> Element:
    return svg(attrs={"xmlns": "http://www.w3.org/2000/svg", "viewBox": "0 0 24 24"}, children=[...])


def bundle(sources: Sequence[Path]) -> bytes: ...  # runs esbuild


def png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


assets = disjoint(
    {f"/cards/{post.slug}.png": png(build_card(post.title)) for post in posts},
    {"/feed.xml": ElementTree.tostring(build_feed(newest_first(posts)[:20]), encoding="utf-8", xml_declaration=True)},
    {"/logo.svg": render(build_logo()).encode()},
    {"/app.js": bundle(sorted(Path("scripts").glob("*.ts")))},
    read_tree(Path("static")),  # {"/robots.txt": b"...", ...}
)
```

Each value is built as the richest thing it can be
(an XML element, an image, an SVG tree)
and encoded by the call that suits it, where the script makes it.
A second kind of PNG, drawn by matplotlib instead of Pillow,
is a second function the author calls; nothing has to dispatch on the value's type.
`bundle` shells out to `esbuild`, which is fine:
the script is the imperative shell, and its I/O happens where the author can see it.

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
    package, _, rest = dotted.partition(".")
    target: object = importlib.import_module(package)
    for name in rest.split("."):  # a method is an attribute of its class, not of a module
        target = getattr(target, name)
    return target


def api_url(dotted: str) -> str:
    package = dotted.partition(".")[0]
    return f"/{package}/reference/#{dotted}"


def build_api_entry(dotted: str) -> Node:
    target = resolve(dotted)
    name = dotted.rpartition(".")[2]
    signature = inspect.signature(target) if callable(target) else ""  # a type alias or constant has none
    return section(
        cls="api",
        attrs={"id": dotted},
        children=[
            h3(children=code(children=f"{name}{signature}")),
            *docs(inspect.getdoc(target) or "").body,
        ],
    )


def fence(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    match node.info:
        case "api":
            return build_api_entry(node.content.strip())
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


def build_reference(package: str, style: str) -> Element:
    module = importlib.import_module(package)
    entries = [build_api_entry(f"{package}.{name}") for name in module.__all__]
    return page(f"{package} reference", [h1(children=package), *entries], style)


def build_guide(source: str, style: str) -> Element:
    return page("Guide", docs(source).body, style)
```

A docstring goes through the same `docs` converter as the guide around it,
so a `py:` link inside a docstring resolves the same way,
and an `api` fence inside one would nest an entry.
`build_api_entry` refers to `docs`, which is built from `fence`, which calls `build_api_entry`;
that is ordinary late binding, since nothing is converted until `docs` exists.
A name that does not import fails at `resolve`, during the build,
and a `py:` link to a name with no entry on its reference page
fails the link check's `#fragment` test.
A cached `build_guide` keys on the guide's source alone:
the module it documents is read while it builds,
which the cache allows because a change to Python code restarts the dev process
(see the dev server, below).

### Searching the built site: a search index

```python
from without_html import attribute, elements_in, text_of


def search_entry(path: str, page: Element) -> dict[str, object]:
    found = tuple(elements_in(page))  # every element, depth first
    return {
        "url": path,
        "title": next((text_of(e) for e in found if e.tag == "h1"), path),
        "headings": [{"id": attribute(e, "id"), "text": text_of(e)} for e in found if e.tag in ("h2", "h3")],
        "text": " ".join(text_of(e) for e in found if e.tag == "main"),
    }


def search_index(pages: Mapping[str, Element]) -> list[dict[str, object]]:
    return [search_entry(path, page) for path, page in pages.items()]
```

This is the case a tree transform is for:
what belongs in the index is found by reading every page,
so there is no earlier point that knew it.
Which client-side library searches `search.json` is the site's choice.

### Checking and writing

```python
from without_site import (
    DIRECTORY_INDEX,
    HTML_SUFFIX,
    HeaderRule,
    Redirect,
    check_links,
    check_media_types,
    check_reachable,
    disjoint,
    headers_file,
    immutable_rules,
    redirects_file,
    sitemap,
    with_precompressed,
    write,
)

moved = [Redirect("/guide/", "/without-site/")]
sitemap_xml = ElementTree.tostring(sitemap(pages, "https://example.com"), encoding="utf-8", xml_declaration=True)
files = disjoint(files, {"/sitemap.xml": sitemap_xml})
check_links(
    pages, known=files.keys(), layout=DIRECTORY_INDEX, redirects=moved
)  # raises naming every internal href, src, #fragment, or redirect that does not resolve
check_media_types(files)  # raises naming every path whose extension names no media type
check_reachable(pages, files, roots=["/", "/robots.txt", "/sitemap.xml"], redirects=moved)  # and every unlinked path
rules = [*immutable_rules([style.path], files), HeaderRule("/*", {"X-Frame-Options": "DENY"})]
host = {"/_headers": headers_file(rules, files), "/_redirects": redirects_file(moved)}
files = disjoint(files, host)  # read by the host, not served, so added after the checks
files = with_precompressed(files, layout=DIRECTORY_INDEX)  # adds /style.3f9a1c.css.br and friends

write(files, Path("public"), layout=DIRECTORY_INDEX)  # /posts/a/ -> posts/a/index.html, served at /posts/a/
write(files, Path("public"), layout=HTML_SUFFIX)  # /posts/a/ -> posts/a.html, served at /posts/a
```

The layout is one value passed to both calls,
because the file a page is written as and the URL a host serves it at
describe the same host:
under `HTML_SUFFIX` a link to `/posts/a/` is broken,
and `check_links` has to know that to say so.

`with_precompressed` adds `.br`, `.zst`, and `.gz` copies beside each compressible file,
the sidecar suffixes `inventory` already serves when a client accepts them,
so the dev server and a static host serve the same precompressed bytes.
Its codings default to `inventory`'s own (brotli, zstd, and gzip):
for a coding with no sidecar `inventory` compresses in memory and logs the missing file,
so a browser accepting zstd would get bytes from the dev server that the host never had.
The codings are a mapping from each coding's name to the function that compresses into it,
which is where a build caches compression.
A page's copy goes beside the file the layout writes it as,
so it takes the same `layout` as `write`.
A host that compresses on its own, as Cloudflare does on the way to each visitor,
gains nothing from the copies, so a site deployed there leaves this step out.

### Telling the host how to serve it

A static host reads a few files as configuration rather than serving them.
Cloudflare (Workers static assets and Pages) reads two, in a format Netlify originated:
[`_headers`](https://developers.cloudflare.com/workers/static-assets/headers/),
a URL pattern per rule with the headers it adds,
and [`_redirects`](https://developers.cloudflare.com/workers/static-assets/redirects/),
a source, a target, and a status per line.
Both are values here (`HeaderRule`, `Redirect`),
and `headers_file` and `redirects_file` encode them,
checking them against the site's own paths first:

- **A rule that matches none of the site's URLs is refused.**
  It sends nothing, and is usually a typo, or a pattern for the other layout.
- **A header two rules set on one URL is refused.**
  Cloudflare applies every matching rule and joins a repeated header with a comma,
  which suits a list and breaks a policy:
  two `Cache-Control` values joined cache by whichever directive a cache reads first,
  and nothing reports it.
- **Cloudflare's limits are enforced**:
  100 header rules and 2,000 characters a line,
  2,000 redirects without a splat and 1,000 characters a line.
  The host ignores a rule past the limit rather than refusing the file,
  so the build refuses it instead.

`immutable_rules(fingerprinted, files)` is the cache policy for fingerprinted files.
The 100-rule limit means a rule per file cannot scale,
so it writes one `<directory>*` rule for the shallowest directory
holding nothing but fingerprinted files,
and a rule per file only for one that sits beside other files.

A redirect keeps a moved page's old URL alive,
so `check_links` follows a link through a redirect as a browser does,
checks each redirect's own target,
and refuses a redirect from a URL the site still serves,
which Cloudflare would answer with the redirect, hiding the file.
`check_preserved(previous, files, redirects=...)` refuses a build
that drops a URL an earlier deployment served without redirecting it,
and `sitemap_urls` reads that earlier list back out of the sitemap that deployment wrote.
It takes the sitemap's bytes and makes no request,
since how the script keeps or gets them
(a copy saved at deploy time, the previous build, a request to the live site)
is the script's choice, as is whether to use a sitemap at all.

### A dev server

```python
import asyncio

from without_site.dev import develop

watched = [Path("content"), Path("static"), Path("style.css")]
asyncio.run(develop(site, watch=watched, port=8123))
```

```console
$ watchfiles --filter python 'python build.py' . packages/
```

`develop` calls `site()` when a watched file changes,
writes the result, serves its files through `inventory` and `serve_asset` and its pages from memory,
and pushes a reload over SSE.
It calls the same function `write(site(), ...)` does,
so the dev build and the production build cannot drift.
The process stays alive between rebuilds, which is what lets the author's caches
make a rebuild cost only what changed.
A change to code needs a new process instead, since no cache key holds a function's code,
and `develop` leaves that to whatever runs the script:
`watchfiles --filter python` restarts it on a change to any `.py` file under its paths,
so a docs build that reads `packages/` through `inspect` gives it `packages/` too,
or an edited docstring is served from a stale cache.
`develop`'s own `watch` holds content only,
since a `.py` file there would start a rebuild with the old code just before the restart.
An open page reloads once the new process is serving,
because its reload script tells one process's builds from another's.

A rebuild that differs from the one before only in stylesheets
reloads only the stylesheets, keeping the page's scroll position and state.
`diff(previous, current)` finds the difference,
and each build carries two ids:
its own, and that of the last build that changed anything else.
A page reloads when the second changes and swaps its stylesheets when only the first does,
so a page that misses intermediate builds still does the right thing.
A fingerprinted stylesheet changes every page that links it, so editing one reloads them.

`preview(directory)` serves what `write` produced, through `inventory`,
for looking at the written output rather than the dev build.
It does not imitate a host's own header rules or redirects.

### Markdown in a `without-web` app

```python
from functools import lru_cache

from without_asgi import Response, html_content
from without_html import DOCTYPE, render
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
    document = page(post.title, [*post.body, *replies], state.style)
    return Response.from_content(200, html_content(render([DOCTYPE, document])))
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
  Replacing mkdocs is a large target, so it is the second consumer, not the first,
  and it waits for a theme to exist:
  either a third party's, or a plain one this repository accepts writing for itself.
- **A small hand-written site, such as a blog.**
  It needs markdown posts with frontmatter, an index, tag pages, and a feed,
  and it exercises collections and pagination,
  which here are ordinary Python (`sorted`, `groupby`, slicing)
  rather than framework concepts.

## What this deliberately does not do

- **No site value, resource type, or dependency graph.**
  The author's script holds the site;
  see [The library holds no site value](#the-library-holds-no-site-value).
- **No template language.** Pages are Python functions returning trees.
- **No hooks, events, or plugin registry.**
  Every step is a function the author calls;
  see [No hooks](#no-hooks-the-author-writes-the-build).
- **No whole-site element rewrite.**
  Each piece of HTML is made where its answer is known;
  see [Insert where you know](#insert-where-you-know-search-only-when-searching-is-the-point).
- **No theme, and no theme system.**
  What mkdocs-material mostly offers is its theme:
  the responsive layout, the navigation and table of contents,
  instant navigation, the search interface, and the colour toggle,
  which are CSS and JavaScript this repository has no particular insight into.
  A theme on `without-site` belongs in a third party's package,
  the way Material is a third party's package on mkdocs.
  It needs no mechanism from `without-site`:
  a theme is functions that build a page's parts
  (its frame, navigation, table of contents, header, and footer)
  and a function returning its CSS and JavaScript as a path-keyed mapping of bytes,
  which the author merges with `disjoint`
  and whose hashed paths the author passes to those functions.
  Overriding part of a theme, which Material does with template blocks,
  is calling the theme's smaller functions and replacing one,
  so the guide's advice to theme authors is to expose those pieces separately
  rather than one function that builds the whole page.
  Build-time features a theme offers, such as social cards, are functions the author calls.
- **No configuration file.** The site is a Python program,
  so there is no configuration language to grow conditionals and loops.
- **No mandated directory layout.** A loader that walks a content directory is
  one function you can skip.
- **No asset bundling.** CSS, JavaScript, and Tailwind come from the tools that
  already do them.
- **No async in the build.** Building is CPU-bound work on local files.
  Async belongs in the dev server,
  and in the author's script only if it has to fetch remote data.

## Decisions

### The library holds no site value

Each form a library-held site value can take
hits a problem the author's own Python already solves:

- **A `Page` for HTML trees and a `File` for bytes** privileges HTML in the core
  and makes every non-HTML function encode its own output.
- **One `Resource` type**, holding a path, a function, and its arguments,
  needs `site.select(post_page)` to recover the types it erased into a mixed container.
  An author holding `posts: list[Post]` never loses them.
- **An encoder table keyed by extension** cannot express two ways to make a PNG
  (Pillow and matplotlib) without dispatching on the value's type inside one entry.
  An encoder on each resource fixes that, at the cost of every resource naming one.
  An author who encodes each value where they make it needs neither.
- **A resource depending on another's value** (a search index over every page,
  a page linking to a hashed bundle) calls for a dependency graph,
  and a transform that changes a value's type calls for re-pairing it with an encoder.
  The script's call order is already that graph,
  and a value of a new type is a new variable.
- **Cross-links between posts** look circular until paths are separated from values:
  a link needs its target's path, which the script computes from parsed data first.

What a site value buys is the library being able to run steps for the author:
detect duplicate paths on every add, key a cache on each resource's arguments,
and build only the page a dev server was asked for.
The first two are the author's (`disjoint` and `functools.lru_cache`),
which makes overriding a path, or caching more or less finely, the author's choice too.
The benchmark found no need for the third:
a warm rebuild of a 1,000-post site takes under a second, most of it writing.
The `Mapping[str, bytes]` contract still leaves room for it:
a script that needs laziness can return a mapping that builds each value on lookup,
and `develop` does not have to change.

### Other decisions

- **Pages are keyed by URL strings.**
  A page links to another by computing the path the target is written at
  (`style.path`, `post_path(slug)`),
  which is what `url_for` gives a `without-web` handler,
  without routes or a `without-web` dependency.
  The link check proves every internal link resolves.
- **`without-html` gains no XML mode.**
  It refuses `element("link")`, since `link` is an HTML void element,
  and both Atom and RSS need a `link` element,
  so a feed is an `ElementTree.Element` the author encodes with `ElementTree.tostring`.
  `atom_feed` builds one, because Atom is a standard whose rules every site would
  otherwise restate (an author on every entry, a link or content on every entry,
  a timezone on every timestamp), and it refuses a feed that breaks them.
- **Nothing remembers which paths were fingerprinted.**
  `hashed` returns a `Hashed` value and keeps no record,
  so the script passes `style.path` to `immutable_rules`
  the way it passes it to the page that links the file.
  A registry `hashed` wrote into would be behaviour no call site shows.
- **The host files are Cloudflare's format, named for it in the docs, not in the API.**
  `headers_file` and `redirects_file` follow Cloudflare's syntax and limits;
  Netlify's format has the same syntax.
  A host with another format gets encoders of its own over the same values.
- **A redirect names one URL.**
  A source has no splat and no placeholder,
  so `check_links`, `check_reachable`, and `check_preserved` know exactly what it covers;
  the dynamic redirects Cloudflare also allows would need a matcher in each.
- **Patterns and redirect sources hold only characters a browser sends unencoded.**
  Cloudflare documents no rule for matching a percent-encoded path,
  and a pattern that never matched would fail silently,
  so one that might is refused.
- **`check_reachable` takes its roots explicitly.**
  The files a crawler or a reader asks for by name (`robots.txt`, a sitemap, a feed)
  are not linked from any page, and only the script knows which it serves,
  so the list of roots is the list of the site's entry points.
- **The core depends on `without-asgi`, for precompression.**
  `with_precompressed` names its copies with `inventory`'s `sidecar_suffix`
  and chooses which files get them with `inventory`'s `is_compressible`,
  so a site written with them is served from them rather than compressed again.
  A copy of those rules in `without-site` would drift from the server that reads the files,
  and the failure would be silent: a missing copy is compressed in memory and logged, not refused.
  It costs the core `without-asgi`'s own dependencies (`without-async`, `without-streams`, brotli),
  none of which a build imports beyond what precompression calls.
- **The dev server is an optional extra, `without-site[dev]`.**
  It passes the package's membership rule (it takes the author's `site` function),
  but it needs `without-http` to serve and watchfiles to watch,
  which a build that only writes files does not.
  It becomes a package of its own only if it grows into one.
  The release script pins an extra's siblings as it pins required ones.
- **Reading a tree is `without-html`'s job.**
  The search index and link check need
  `elements_in(node)`, `attribute(element, name)`, and `text_of(node)`,
  and only `without-html` knows what a tree holds:
  how a `Markup` child reads as text, and how attribute names match.
  Attribute values are stored as given and escaped when rendered, as text children are,
  so `attribute` is a lookup rather than an inverse of the escaping.
  Reading is not the transforming the without-html guide leaves to the layers above.
  The walk is `elements_in` rather than `elements`,
  because `without_html.elements` is the module the constructors are generated into,
  and importing it rebinds that name on the package.
- **The API reference generator starts as code in this repository's docs build**,
  in the place `docs/hooks.py` holds today,
  and becomes a package depending on `without-site` and `without-markdown`
  when a second project wants it.
  Its interface is a function returning a path-keyed mapping of trees.
- **The whole build is held in memory.**
  A probe of 200 markdown-shaped pages (about 300 elements each)
  measured 155 bytes per element, 47 kB per page,
  about 8x the rendered HTML; real prose, with longer text runs, is probably lower.
  That puts this repository's docs at under 10 MB and a 1,000-post blog near 50 MB,
  and only a site in the tens of thousands of pages at hundreds of MB.
  Trees are immutable, so a cached header or navigation subtree is held once
  and referenced by every page.
  Once a page is encoded, the script can drop its tree and hold only the bytes.
- **Build speed is measured in the first slice, before anything is optimized.**
  `just bench-site` builds the example blog from a generated corpus
  and times parsing, building, encoding, checking, precompressing, and writing separately,
  cold and with warm caches,
  with a directory of binary assets large enough that copying them is not free.

### What the benchmark measured

One run of `just bench-site --repeat 3` at its defaults
(1,000 posts and 100 random-byte images of 500 kB,
1,109 pages and 4,555 files with the precompressed copies, 56 MB written),
on a 4-core Linux VM with a load average under 1,
best of three runs per phase:

| phase       | cold     | share | warm    |
|-------------|----------|-------|---------|
| parse       | 1,246 ms | 36%   | 27 ms   |
| build       | 61 ms    | 2%    | 21 ms   |
| encode      | 61 ms    | 2%    | 54 ms   |
| check       | 131 ms   | 4%    | 115 ms  |
| precompress | 1,609 ms | 46%   | 34 ms   |
| write       | 381 ms   | 11%   | 383 ms  |
| total       | 3,488 ms |       | 634 ms  |

Peak resident memory was 258 MB.
What it says about each question this plan left to it:

- **Precompression dominates a cold build, and caching on content fixes a rebuild.**
  Brotli at quality 11 is about 90% of it:
  timed apart over the same 1,114 compressible files (2.8 MB),
  brotli took 4.9 s, zstd at level 19 0.4 s, and gzip at level 9 0.06 s.
  All three release the GIL while they work,
  so `with_precompressed` compresses on a pool of threads,
  which on four cores took the phase from 5.8 s to 1.6 s.
  The blog wraps each compress function in an `lru_cache` keyed on the bytes,
  which is the content-keyed cache [the caching section](#duplicates-and-caching-are-the-authors) predicted,
  and the warm phase is 2% of the cold one.
- **`build_post` hashing its tree is not a cost.**
  The whole warm build phase, every page's cache lookup included, is 22 ms,
  so `build_post` keeps its `Post` argument.
- **Writing is most of a warm rebuild**,
  60% of it, because `write` writes every file again, the unchanged images included.
  Writing on threads didn't help, and a third of the phase is removing the previous output.
  This is the measurement [Serving from memory](#future-work) waits for;
  at well under a second for this site, it does not yet bind.
- **A full rebuild is fast enough with warm caches**,
  so the lazy site mapping is not needed.
- **Memory is in line with the estimate** in [Other decisions](#other-decisions):
  the trees, the encoded files, and every cache's entries fit in a quarter of a gigabyte.

## Future work

Deferred until a consumer or a measurement asks for them:

- **A lazy site mapping for the dev server**,
  building only the page a browser asked for,
  if a full rebuild is too slow even with warm caches;
  the benchmark's warm rebuild of 1,000 posts is under a second.
- **A streaming build**, if memory ever binds:
  a site as an iterable of `(path, bytes)` pairs that `write` consumes as they come,
  with whole-site checks keeping only what they need
  (each page's path, outgoing links, anchor ids, and search entry).
- **Freezing a `without-web` app**:
  driving it through `asgi_client` and collecting responses into a `Mapping[str, bytes]`,
  a second source for the same contract.
  It depends on `without-http`, so it would not live in `without-site`.
- **A generic `paginate`**, once a second site wants one.
- **A shared page shape for themes**
  (a page's title, table of contents, and place in the navigation),
  so content can move between themes,
  once two themes exist and agree on one.
  The first theme discovers it; `without-site` adopts what they share.
- **Serving every file from memory**, by teaching `without-asgi`'s `Asset` to hold bytes,
  if writing the dev build to disk shows up as a cost.
  Writing is most of a warm rebuild in the benchmark, but under half a second.
  The smaller fix, writing only what `diff` says changed
  by hardlinking each unchanged file from the previous build's directory,
  was measured and not built:
  over 4,400 small files it took writing from about 230 ms to about 150 ms,
  a constant factor that does not change whether writing binds.

## Open questions

- **How the API reference reads Python:**
  importing modules and using `inspect`,
  or reading them statically with [griffe](https://github.com/mkdocstrings/griffe).

## First slice

Markdown to a written directory, end to end, for one small site.

- [x] `without-html`: `elements_in`, `attribute`, and `text_of` for reading a tree
- [x] `without-markdown`: a converter over markdown-it-py with per-node functions,
  escaped raw HTML by default, and front matter returned as text
- [x] `without-site`: `write` with the URL-to-file mapping as an argument,
  `disjoint`, `hashed`, `check_links`, and `check_media_types`, with tests on the pure functions
- [x] An `integration` example site (`integration.blog`): posts, a paginated index,
  tag pages, and a feed, written as a `site()` function in parse, build, and encode phases,
  with its static files read by `read_tree`
- [x] A benchmark of the example site,
  timing parsing, building, encoding, precompressing, and writing separately,
  cold and with warm caches, with a directory of binary assets alongside the posts
- [x] `develop`: rebuild on file change in a worker thread,
  serve through `inventory` and `serve_asset`, reload over SSE,
  shipped as the `without-site[dev]` extra
- [x] `with_precompressed` and `sitemap`, used by the example site

The second slice: what a deployed site needs beyond its files, used by the example site.

- [x] `Hashed.integrity`, linked from the example site's pages
- [x] `atom_feed` and `AtomEntry`, building the example site's feed
- [x] `HeaderRule`, `headers_file`, and `immutable_rules`, writing Cloudflare's `_headers`
- [x] `Redirect` and `redirects_file`, writing `_redirects`,
  with `check_links` following redirects
- [x] `check_reachable`, with explicit roots
- [x] `check_preserved` and `sitemap_urls`
- [x] `diff`, and the dev server reloading only stylesheets when nothing else changed
- [x] `preview`, serving a written directory, in the `dev` extra
