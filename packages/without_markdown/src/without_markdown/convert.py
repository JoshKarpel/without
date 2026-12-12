from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.token import Token
from markdown_it.tree import SyntaxTreeNode
from mdit_py_plugins.gfm import gfm_plugin
from without_html import Child
from without_html import Element
from without_html import Node
from without_html import VoidElement

from without_markdown.renderers import RENDERERS
from without_markdown.renderers import Renderer

# How deep a document's tree may nest before conversion refuses it.
#
# markdown-it caps how deeply *blocks* nest (`maxNesting`, 20 under `gfm()`), but nothing
# caps inline emphasis: five thousand `*` around a word parse into a tree 2,500 levels
# deep, and building a `SyntaxTreeNode` from that recurses past Python's limit inside
# markdown-it-py itself. A visitor can write that, so the depth is checked on the flat
# token stream first, where it costs one pass and no recursion, and the refusal is a
# `ValueError` an application can turn into a rejected submission.
#
# A hundred is far past any document a person writes on purpose (blocks alone stop at
# twenty) and leaves the tree builder and the converter a few hundred frames between them,
# well inside the default recursion limit wherever in a program the converter is called.
MAX_DEPTH = 100


@dataclass(frozen=True, slots=True)
class Document:
    """
    One markdown document, converted.

    `front_matter` is the raw text between the `---` fences at the top of the source, or
    `None` when there are none. It is returned as text because it is the caller's input
    to parse into a type of its own: TOML through `tomllib`, or YAML through whichever
    library the caller already uses.

    `body` is the rest of the document as `without-html` children, ready to place in a
    page. It is a tuple, so a value holding it stays hashable and can key a cache.
    """

    front_matter: str | None
    body: tuple[Child, ...]


def gfm() -> MarkdownIt:
    """
    A new parser for GitHub Flavored Markdown with front matter.

    CommonMark, plus what GitHub adds to it: tables, strikethrough, bare-URL autolinks,
    task lists, alerts (`> [!NOTE]`), and footnotes, from mdit-py-plugins' `gfm_plugin`.
    Front matter (`---` fences at the top) is enabled as well, since `Document` has a
    place for it.

    A function rather than a shared instance, because a `MarkdownIt` is mutable:
    `.enable()`, `.use()`, and its `options` change it in place, so one held at module
    level would let any caller change what every other converter parses. Options that
    only markdown-it's own HTML renderer reads (`breaks`, `langPrefix`, `xhtmlOut`,
    `highlight`) have no effect here, since the renderers decide the HTML. Configure the
    one this returns and pass it to `converter`:

    ```python
    from mdit_py_plugins.dollarmath import dollarmath_plugin

    convert = converter({**RENDERERS, "math_inline": ..., "math_block": ...}, gfm().use(dollarmath_plugin))
    ```
    """
    return MarkdownIt("commonmark").use(gfm_plugin, front_matter=True)


def converter(
    renderers: Mapping[str, Renderer] = RENDERERS, parser: MarkdownIt | None = None
) -> Callable[[str], Document]:
    r"""
    A function from markdown source to a `Document`, rendering each node with `renderers`.

    The tree is converted bottom-up. Each node's children are converted first, then the
    renderer for the node's type receives the node and its converted children and returns
    the node's HTML. A renderer that returns a sequence puts its items in the node's
    place among its parent's children, and one that returns `None` drops the node.

    ```python
    convert = converter({**RENDERERS, "table": lambda node, children: table(cls="striped", children=children)})
    convert("| a |\n|---|\n| 1 |").body
    ```

    `renderers` is copied when the converter is made, so changing the mapping afterwards
    does not change a converter that already exists. `parser` is the caller's and is held,
    not copied, so configure it before making the converter; it defaults to a new `gfm()`.

    Converting raises `LookupError` naming a node type `renderers` has no function for,
    which happens when the parser has a plugin enabled that the mapping does not cover,
    and `ValueError` for a document nesting deeper than `MAX_DEPTH`.
    """
    table = frozendict(renderers)
    markdown = gfm() if parser is None else parser

    def convert(source: str) -> Document:
        tokens = markdown.parse(source)
        refuse_deep(tokens)
        front_matter: str | None = None
        body: list[Child] = []
        for node in SyntaxTreeNode(tokens).children:
            if node.type == "front_matter":
                front_matter = node.content
            else:
                body.extend(converted(node, table))
        return Document(front_matter, tuple(body))

    return convert


def converted(node: SyntaxTreeNode, renderers: Mapping[str, Renderer]) -> tuple[Child, ...]:
    """`node` and everything below it as children, its own renderer's result flattened one level."""
    try:
        render = renderers[node.type]
    except KeyError:
        raise LookupError(
            f"no renderer for markdown node type {node.type!r}: add one to the converter's renderers"
        ) from None
    children: list[Child] = []
    for each in node.children:
        children.extend(converted(each, renderers))
    return flattened(render(node, tuple(children)))


def flattened(result: Node) -> tuple[Child, ...]:
    """
    A renderer's result as the children it stands for.

    One level, the way a `without-html` constructor flattens its `children`: a renderer
    returning `[hr(), section(...)]` puts two children in its node's place. A nested
    list left inside that one would stay a list, and raise when the tree is rendered.
    """
    # Concrete types first: they are what renderers return, and an `isinstance` against
    # an abstract base class costs several times as much.
    if isinstance(result, str | Element | VoidElement):
        return (result,)
    if result is None:
        return ()
    if isinstance(result, tuple | list | Sequence | Iterator):
        return tuple(result)
    return (result,)


def refuse_deep(tokens: Sequence[Token]) -> None:
    """
    Raise `ValueError` if the tree `tokens` build would nest deeper than `MAX_DEPTH`.

    Walks the flat stream with an explicit stack rather than recursing, since the
    documents this exists to catch are the ones that would overflow a recursive walk.
    Depth counts the way `SyntaxTreeNode` nests: an opening token starts a level its
    closing token ends, and a token's `children` (an `inline` block's content, an
    image's description) sit one level below it.
    """
    pending: list[tuple[Sequence[Token], int]] = [(tokens, 0)]
    while pending:
        stream, level = pending.pop()
        for token in stream:
            if token.nesting < 0:
                level -= 1
                continue
            depth = level + 1
            if depth > MAX_DEPTH:
                raise ValueError(f"markdown nests more than {MAX_DEPTH} levels deep")
            if token.nesting > 0:
                level = depth
            if token.children:
                pending.append((token.children, depth))
