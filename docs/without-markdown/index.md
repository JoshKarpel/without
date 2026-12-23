# without-markdown

`without-markdown` converts markdown
into [`without-html`](../without-html/index.md) trees.
It parses with
[markdown-it-py](https://github.com/executablebooks/markdown-it-py),
then calls one function for each node to produce that node's HTML.
You can replace any of those functions,
so you decide how a heading anchor, a cross-reference,
or a mermaid block renders while the converter still has the parsed node.
The [`without_markdown` API reference](reference.md)
lists every function and type.

```python
from without_html import render
from without_markdown import converter

convert = converter()
document = convert("---\ntitle = 'Hello'\n---\n# Hello\n\nSome *markdown*.")

document.front_matter  # "title = 'Hello'"
render(document.body)  # '<h1>Hello</h1><p>Some <em>markdown</em>.</p>'
```

The package depends on `without-html` and nothing else in the workspace.
You can use it to build a static site,
or in a [`without-web`](../without-web/index.md) application
that renders a README, a changelog, or a visitor's comment.

## The output is a tree, not a string

`Document.body` is a tuple of `without-html` children.
You can place it in a page directly:
`article(children=[h1(children=title), *document.body])`.

Other code can also read the tree.
A search index can collect its headings and text,
and a link checker can walk its `href`s.
With a string of HTML, each would first have to parse
HTML that the converter had already understood.

The body is a tuple of immutable elements, so a `Document` is hashable.
You can therefore pass one to a function that is cached on its arguments
(see [Caching is yours](#caching-is-yours)).

## One function per node type

markdown-it parses a document into a tree of `SyntaxTreeNode`s.
Each node has a `type`, such as `heading`, `link`, `fence`, or `table`.
A **renderer** is the function that produces the HTML for one node type:

```python
type Renderer = Callable[[SyntaxTreeNode, tuple[Child, ...]], Node]
```

The converter works from the bottom of the tree up.
It converts a node's children first,
then calls the renderer for the node's type with the node
and its converted children.

The node carries everything markdown-it recorded about it:
`node.tag`, `node.attrs`, `node.content` for a leaf's text,
`node.info` for a fence's info string,
and `node.meta` for what a plugin attached.

A renderer returns any `without-html` `Node`:

- An element takes the node's place.
- A sequence puts several children in the node's place.
  The converter flattens it one level, as a constructor does with `children`.
- `None` drops the node.
- A `Markup` renders verbatim.

### Replace a renderer

`RENDERERS` holds the default renderer
for each node type the default parser produces.
To change how a node renders, merge your own function over it:

```python
from without_html import pre, table
from without_markdown import RENDERERS, converter


def fence(node, children):
    if node.info.strip() == "mermaid":
        return pre(cls="mermaid", children=node.content)
    return RENDERERS["fence"](node, children)


convert = converter(
    {
        **RENDERERS,
        "fence": fence,
        "table": lambda node, children: table(cls="striped", children=children),
    }
)
```

A renderer can call the default for the cases it doesn't handle,
as `fence` does here.

Each converter has its own renderers, passed as an argument,
so one program can hold several converters that render differently.
`RENDERERS` is read-only,
and `converter` copies the mapping you pass it.
Editing that mapping later doesn't change a converter you already built.

### A node type with no renderer raises

If you enable a parser plugin, it can produce node types
that `RENDERERS` doesn't cover.
Converting a document that contains one raises `LookupError`:

```python
from mdit_py_plugins.dollarmath import dollarmath_plugin

convert = converter(RENDERERS, gfm().use(dollarmath_plugin))
convert("costs $x^2$")
# LookupError: no renderer for markdown node type 'math_inline': add one to the converter's renderers
```

To fix it, add a renderer for that type.
Skipping the node instead would silently drop part of the document.

## Raw HTML is escaped unless you say otherwise

By default, raw HTML in the markdown renders as text.
`RAW_HTML` holds the two renderers that pass it through verbatim.
Use them only for markdown that the site's own author wrote:

```python
posts = converter({**RENDERERS, **RAW_HTML})  # the author's markdown: their HTML is theirs
comments = converter()  # a visitor's markdown: their HTML renders as text
```

Escaping is the default because the two possible mistakes differ in cost.
An author whose HTML shows up escaped sees it on the first page they open.
An application that renders a visitor's HTML verbatim has an injection hole,
and nothing reports it.
Building two converters makes trust a property of the converter
that each call site uses, rather than a flag passed to a shared one.

markdown-it also refuses some link targets, whichever renderers you use:
`javascript:`, `vbscript:`, and `file:` URLs,
and `data:` URLs other than GIF, PNG, JPEG, and WebP images.
A link in a visitor's markdown therefore can't carry a script.

`RAW_HTML` passes every tag through.
There is no list of allowed tags,
and GitHub's filter of disallowed tags
(`<script>`, `<style>`, `<iframe>`, and a few more) is not applied.
If you want to allow some HTML from an author you don't fully trust,
use a separate sanitizer.

## The parser

`gfm()` returns a new markdown-it parser for GitHub Flavored Markdown.
It supports CommonMark plus tables, strikethrough, bare-URL autolinks,
task lists, alerts (`> [!NOTE]`), and footnotes,
from mdit-py-plugins' `gfm_plugin`, and it enables front matter.

Every node type it produces has a default renderer.
The defaults produce the same elements and attributes
as markdown-it's own renderer, except [where they depart from it](#where-the-defaults-depart-from-markdown-it).

### Configure the parser

To enable other syntax, configure a parser and pass it as `parser`.
Finish configuring it before you build the converter,
because `converter` holds the parser rather than copying it.

`gfm` is a function rather than a shared parser because a `MarkdownIt` is mutable.
Its `.enable()` and `.use()` methods and its `options` change it in place,
so code that changed a shared one would change what every converter parses.

markdown-it-py is a dependency, so you can't substitute a different parser.
Renderers are written against one parser's tokens,
so a different parser needs a different converter.
That would be a separate package producing the same trees.

## Front matter is returned, not interpreted

`Document.front_matter` is the raw text between the `---` fences at the top
of the source, or `None` if there are none.
You parse it, because only your application knows what type it should become.
TOML needs no extra dependency, and YAML works with any library you already use:

```python
import tomllib

document = convert(source)
meta = tomllib.loads(document.front_matter or "")
```

## Attributes markdown-it sets pass through

The default renderers copy each node's `attrs` onto the element they build.
They move `class` to `cls`, because `without-html` accepts classes only there.
Some of these attributes come from markdown-it itself:
a table cell's alignment, an alert's kind, and an ordered list's `start`.
Others come from plugins, which then need no renderer of their own:

```python
from mdit_py_plugins.attrs import attrs_block_plugin

convert = converter(RENDERERS, gfm().use(attrs_block_plugin))
render(convert("{#intro .lead}\nHello").body)
# '<p class="lead" id="intro">Hello</p>'
```

A plugin such as `attrs_plugin` therefore lets the markdown's author
set attributes on your page.
By default it drops event handlers (`onerror`)
and URLs that markdown-it refuses (`javascript:`).
It keeps everything else, including a `style` that can cover the page.
For markdown you don't trust, leave such a plugin out,
or pass it a list of allowed attributes, such as `allowed=("id", "class")`.

## Where the defaults depart from markdown-it

- **An image's `alt` keeps inline code.**
  markdown-it leaves a code span out of an `alt`,
  so ``![the `render` function](...)`` would lose the word "render".
  The default renderer keeps it.
- **An escaped HTML block is preformatted.**
  With raw HTML disabled, markdown-it writes an HTML block as a paragraph,
  which collapses its line breaks.
  The default renderer writes it as a `pre`, which keeps them.
- **Options for markdown-it's own renderer have no effect.**
  markdown-it reads `breaks`, `langPrefix`, `xhtmlOut`, and `highlight`
  only in its HTML renderer, which the converter doesn't use.
  To turn a soft line break into `<br>`, for example,
  replace the `softbreak` renderer.

## Footnote ids are per document

Each document numbers its footnotes from one,
and the ids follow the numbers (`fn1`, `fnref1`).
If you place two documents on one page, their footnotes link into each other.
To prevent that, give each document its own prefix
by replacing the three renderers that write footnote ids and links:
`footnote_ref`, `footnote`, and `footnote_anchor`.

## Nesting is bounded

Converting a document raises `ValueError`
if it nests more than `MAX_DEPTH` (100) levels.
That is far deeper than a document anyone writes on purpose.

markdown-it limits how deeply blocks nest, but not inline emphasis.
Five thousand `*` around a word parse into a tree thousands of levels deep,
and building that tree would overflow Python's recursion limit
inside markdown-it-py.
The converter checks the depth first, on the parser's flat list of tokens.

If your application converts visitors' markdown,
catch the error where the markdown arrives and reject the submission.
Otherwise you store something that fails on every page it appears on.

## Caching is yours

A converter parses its source again each time you call it.
If you convert the same source repeatedly, cache the call,
keyed on the source text:

```python
from functools import lru_cache


@lru_cache(maxsize=10_000)
def comment_body(source: str) -> tuple[Child, ...]:
    return comments(source).body
```

A hit skips both parsing the source and building the tree.
The `without-html` guide explains
[why to cache a function on its arguments](../without-html/index.md#caching-is-yours-not-this-layers).

## What this deliberately does not do

- **No syntax highlighting.**
  A fence renders as `<pre><code class="language-...">`,
  the class that highlight.js and Prism look for.
  To highlight at build time, replace the `fence` renderer.
- **No heading ids or table of contents.**
  Your site decides how to spell an id
  and what to do when two headings share one.
  Set ids in a `heading` renderer, which receives the heading's text.
- **No HTML sanitizer.**
  [Raw HTML](#raw-html-is-escaped-unless-you-say-otherwise)
  is either escaped or passed through whole.
- **No string output.**
  Call `render(document.body)` to get a string.
