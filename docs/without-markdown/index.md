# without-markdown

Markdown into [`without-html`](../without-html/index.md) trees.
The converter parses
with [markdown-it-py](https://github.com/executablebooks/markdown-it-py)
and hands each node to a function you can replace,
so a heading anchor, a cross-reference,
or a mermaid block becomes the right HTML at the moment it is parsed.
See the [`without_markdown` API reference](reference.md) for the full surface.

```python
from without_html import render
from without_markdown import converter

convert = converter()
document = convert("---\ntitle = 'Hello'\n---\n# Hello\n\nSome *markdown*.")

document.front_matter  # "title = 'Hello'"
render(document.body)  # '<h1>Hello</h1><p>Some <em>markdown</em>.</p>'
```

It depends on `without-html` and on nothing else in the workspace.
A static site is one use, and a [`without-web`](../without-web/index.md)
application rendering a README, a changelog, or a visitor's comment is another:
the converter is a value library, the way `without-html` is.

## The output is a tree, not a string

`Document.body` is a tuple of `without-html` children, ready to place in a page:
`article(children=[h1(children=title), *document.body])`.
A string of HTML would be easier to produce and would be opaque to everything
after it, while a tree can be read: a search index can collect its headings
and text, and a link checker can walk its `href`s,
without parsing HTML that was written a moment earlier.

The body is a tuple of immutable elements, so a `Document` is a hashable value.
That is what lets a function taking one be cached on its arguments
(see [Caching is yours](#caching-is-yours)).

## One function per node type

markdown-it parses a document into a tree of `SyntaxTreeNode`s,
each with a `type` (`heading`, `link`, `fence`, `table`, ...).
The converter walks that tree bottom-up:
each node's children are converted first,
then the **renderer** for the node's type receives the node
and its converted children and returns the node's HTML.

```python
type Renderer = Callable[[SyntaxTreeNode, tuple[Child, ...]], Node]
```

A renderer returns any `without-html` `Node`.
One element is the common case;
a sequence puts several children in the node's place,
flattened one level the way a constructor's `children` is;
`None` drops the node; and a `Markup` renders verbatim.
The node carries everything markdown-it knew about it: `node.tag`, `node.attrs`,
`node.content` for a leaf's text, `node.info` for a fence's info string,
and `node.meta` for what a plugin attached.

`RENDERERS` holds the defaults, one per node type the default parser produces,
and changing how a node renders is a dictionary merge:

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

The defaults are exposed so a renderer can delegate to one for the cases it does
not handle, as `fence` does here.
`RENDERERS` itself is read-only, so a merge is the only way to change it,
and one converter's renderers never leak into another's.
The converter copies its mapping when it is made,
so editing the dictionary afterwards changes nothing already built.

This is the one place the package calls back into your code,
and it is an argument rather than a hook: you build a converter
and pass it around, and can hold two with different renderers at once.
Nothing is registered anywhere a third party could reach.

### A node type with no renderer raises

Enabling a parser plugin is your act,
so a node the mapping does not cover is a bug in code you own.
Converting raises `LookupError` naming the type, and the fix
(add a renderer) is in the message:

```python
from mdit_py_plugins.dollarmath import dollarmath_plugin

convert = converter(RENDERERS, gfm().use(dollarmath_plugin))
convert("costs $x^2$")
# LookupError: no renderer for markdown node type 'math_inline': add one to the converter's renderers
```

Silently skipping the node would drop the reader's content without a word,
which is the failure this refuses.

## Raw HTML is escaped unless you say otherwise

The default renderers for `html_block`
and `html_inline` show raw HTML as the text it is.
`RAW_HTML` holds the pair that passes it through verbatim,
for markdown the site's own author wrote:

```python
posts = converter({**RENDERERS, **RAW_HTML})  # the author's markdown: their HTML is theirs
comments = converter()  # a visitor's markdown: their HTML renders as text
```

The two ways to be wrong are not alike.
An author whose HTML shows up escaped sees it on the first page they open;
an application that renders a visitor's comment verbatim has an injection hole
that nothing reports.
So trust is decided by which converter a call site uses,
rather than by a flag threaded through one of them.

markdown-it already refuses `javascript:`, `vbscript:`, `file:`,
and non-image `data:` URLs as link targets,
so a link in a visitor's markdown cannot carry script either.
`RAW_HTML` is all or nothing:
there is no allowlist of tags, and GitHub's filter of disallowed raw tags
(`<script>`, `<style>`, `<iframe>`, and a few more) is not applied.
Markdown that needs some HTML and is
not trusted with all of it needs a sanitizer, which is a layer of its own.

## The parser

`gfm()` returns a new markdown-it parser for GitHub Flavored Markdown:
CommonMark, plus tables, strikethrough, bare-URL autolinks, task lists, alerts
(`> [!NOTE]`), and footnotes, from mdit-py-plugins' `gfm_plugin`,
with front matter enabled as well.
Every node type it produces has a default renderer,
and the defaults build the same tree markdown-it's own HTML renderer writes,
so switching to this converter changes nothing you did not ask to change.

It is a function rather than a shared parser, because a `MarkdownIt` is mutable:
`.enable()`, `.use()`, and its `options` change it in place, and one held
at module level would let any caller change what every other converter parses.
Configure the one it returns and pass it as `parser`; `converter` holds it
rather than copying it, so finish configuring before you build the converter.

markdown-it-py is a dependency rather than an argument.
A converter is written against one parser's token stream,
so choosing the parser *is* choosing the converter,
and a different parser would be a sibling package producing the same trees.
Which syntax extensions are enabled stays yours, through the parser you pass.

## Front matter is returned, not interpreted

`Document.front_matter` is the raw text between the `---` fences at the top
of the source, or `None` when there are none.
Parsing it is yours, because it is inbound data and its type is yours:
TOML through the standard library's `tomllib` adds no dependency,
and YAML through whichever library you already use.

```python
import tomllib

document = convert(source)
meta = tomllib.loads(document.front_matter or "")
```

## Attributes markdown-it sets pass through

The default renderers put each node's `attrs` on the element they build,
moving `class` to `cls` because `without-html` takes classes only there.
That covers what markdown-it sets itself (a table cell's alignment,
an alert's kind, an ordered list's `start`) and what a plugin sets,
with no renderer of its own:

```python
from mdit_py_plugins.attrs import attrs_block_plugin

convert = converter(RENDERERS, gfm().use(attrs_block_plugin))
render(convert("{#intro .lead}\nHello").body)
# '<p class="lead" id="intro">Hello</p>'
```

Passing a plugin's attributes through means a plugin like `attrs_plugin` decides
what the markdown's author can set.
By default it drops event handlers (`onerror`) and URLs markdown-it refuses
(`javascript:`), but keeps everything else,
including a `style` that can cover the page.
For markdown you do not trust, leave such a plugin out
or pass it an explicit list, such as `allowed=("id", "class")`.

## Where the defaults depart from markdown-it

- **An image's `alt` keeps inline code.** markdown-it drops a code span
  from an `alt`, so ``![the `render` function](...)`` describes "the function";
  the default keeps it.
- **An escaped HTML block is preformatted.**
  With raw HTML disabled, markdown-it writes a block as a paragraph,
  which collapses its line breaks;
  the default writes it as a `pre`, so a multi-line block keeps its lines.
- **Footnote ids are per document.**
  Footnotes are numbered from one in each document, and their ids
  (`fn1`, `fnref1`) are too,
  so two documents placed on one page link into each other's notes.
  A page that holds several gives the three footnote renderers that write ids
  (`footnote_ref`, `footnote`, and `footnote_anchor`) a prefix of its own.
- **Render-time parser options have no effect.** markdown-it reads `breaks`,
  `langPrefix`, `xhtmlOut`, and `highlight` only in its own HTML renderer,
  which the converter does not use,
  so setting them on the parser changes nothing.
  A softbreak that should become `<br>` is a `softbreak` renderer of your own.

## Nesting is bounded

markdown-it caps how deeply blocks nest, but not inline emphasis:
five thousand `*` around a word parse into a tree thousands of levels deep,
which overflows Python's recursion limit
while markdown-it-py builds its syntax tree.
Converting checks the depth on the flat token stream first
and raises `ValueError` past `MAX_DEPTH` (100) levels,
far past any document written on purpose.
An application converting visitors' markdown can catch it
where the markdown arrives and reject the submission,
rather than storing something that fails every page it appears on.

## Caching is yours

Parsing is where the time goes,
so a converter called again on the same source is the thing worth caching,
and the cache belongs to the caller, keyed on the source text:

```python
from functools import lru_cache


@lru_cache(maxsize=10_000)
def comment_body(source: str) -> tuple[Child, ...]:
    return comments(source).body
```

This is the component-boundary caching the
[`without-html` guide recommends](../without-html/index.md#caching-is-yours-not-this-layers):
the key is small, and a hit skips the parse and the tree as well as the render.

## What this deliberately does not do

- **No syntax highlighting.**
  A fence renders as `<pre><code class="language-...">`,
  the class highlight.js and Prism look for;
  highlighting at build time is a `fence` renderer of your own.
- **No heading ids or table of contents.**
  How an id is spelled, and what happens when two headings share one,
  is a site's decision, and a `heading` renderer is where to make it:
  it has the heading's text in hand.
- **No HTML sanitizer.**
  Raw HTML is escaped or passed through whole (see above).
- **No string output.**
  `render(document.body)` is one call away,
  and the tree is what everything after the converter wants to read.
