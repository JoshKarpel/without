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
```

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
  `without-configmap`'s `watch_config` with `sample` is close to this shape.
  It is built around the ConfigMap `..data` symlink swap,
  and whether it watches a tree recursively is unchecked,
  so the shared piece may be a directory-watch stream that both packages use.
  Live reload is an SSE stream (`event_stream`) announcing that the site moved on.

## Sources are leaf converters

### Markdown

A markdown converter turns a markdown string into a `Node` tree,
not into `Markup`.
`Markup` is easier to produce, but it is opaque,
and every transform above (link checking, heading anchors,
table-of-contents extraction) needs the structure.
The parser is an argument, because the alternatives are real
([markdown-it-py](https://github.com/executablebooks/markdown-it-py),
[mistune](https://github.com/lepture/mistune),
[Python-Markdown](https://github.com/Python-Markdown/markdown))
and trade CommonMark conformance against extensions and speed.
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
Cross-references in a docstring (``[`Node`][without_html.Node]``)
resolve through a function the generator passes into the converter,
mapping a dotted name to a URL path in the site,
and the link check then proves every one of them resolves.
Whether to import modules and use `inspect`,
or read them statically with [griffe](https://github.com/mkdocstrings/griffe)
(which mkdocstrings uses), is open.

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
