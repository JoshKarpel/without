from __future__ import annotations

from collections.abc import Callable
from collections.abc import Mapping
from functools import partial
from types import MappingProxyType

from markdown_it.common.utils import unescapeAll
from markdown_it.tree import SyntaxTreeNode
from without_html import AttributeValue
from without_html import Child
from without_html import ElementConstructor
from without_html import Markup
from without_html import Node
from without_html import a
from without_html import blockquote
from without_html import br
from without_html import code
from without_html import div
from without_html import em
from without_html import h1
from without_html import h2
from without_html import h3
from without_html import h4
from without_html import h5
from without_html import h6
from without_html import hr
from without_html import img
from without_html import input_
from without_html import li
from without_html import ol
from without_html import p
from without_html import pre
from without_html import s
from without_html import section
from without_html import strong
from without_html import sup
from without_html import table
from without_html import tbody
from without_html import td
from without_html import th
from without_html import thead
from without_html import tr
from without_html import ul

# How one markdown node becomes HTML: the node as markdown-it parsed it, and its children
# already converted. Returning a sequence puts several children in the node's place, and
# returning `None` drops the node.
type Renderer = Callable[[SyntaxTreeNode, tuple[Child, ...]], Node]


def split_attributes(node: SyntaxTreeNode) -> tuple[str | None, dict[str, AttributeValue]]:
    """
    The attributes markdown-it set on `node`, in the two arguments a constructor takes.

    markdown-it puts classes in its attribute list (an alert's kind, a task list item),
    where `without-html` refuses them, so `class` moves to `cls`. Passing the rest
    through is what lets a parser plugin that sets attributes (`{#id .class}` from
    `attrs_plugin`) work with the default renderers and no code of its own.

    The values are copied rather than read in place: `node.attrs` is the token's own
    dictionary, and a renderer that edited it would change what every later reader of
    the same tokens sees.
    """
    attrs: dict[str, AttributeValue] = {
        name: value if isinstance(value, str | int) else str(value) for name, value in node.attrs.items()
    }
    cls = attrs.pop("class", None)
    return (None if cls is None else str(cls)), attrs


def carrying_attributes(construct: ElementConstructor, node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    `construct` around `children`, with markdown-it's attributes on it: the renderer, once
    `construct` is bound with `partial`, for a node that is one element around its children.
    """
    cls, attrs = split_attributes(node)
    return construct(cls=cls, attrs=attrs, children=children)


def plain_text(node: SyntaxTreeNode) -> str:
    """
    The text a reader sees in `node`'s descendants, with the markup dropped.

    For an image's `alt`, which is an attribute and so cannot hold the emphasis its
    markdown may carry. markdown-it's own renderer leaves inline code out of an `alt`;
    this keeps it, since its text is part of what the image's description says.
    """
    return "".join(text_of(each) for each in node.walk(include_self=False))


def text_of(node: SyntaxTreeNode) -> str:
    """
    What one inline node contributes to `plain_text`, apart from its children.

    A node with no text of its own (emphasis, a link) contributes nothing here, and its
    children, which `walk` reaches anyway, contribute theirs.
    """
    match node.type:
        case "text" | "code_inline":
            return node.content
        case "softbreak" | "hardbreak":
            return "\n"
        case _:
            return ""


def unwrapped(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    The children with nothing around them.

    For `inline`, which markdown-it uses to hold a block's inline content and which has
    no element of its own.
    """
    return children


def text(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """Plain text, escaped when the tree is rendered."""
    return node.content


def softbreak(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """A line break inside a paragraph's source, which a browser shows as a space."""
    return "\n"


def hardbreak(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """A line ending in two spaces or a backslash."""
    cls, attrs = split_attributes(node)
    return br(cls=cls, attrs=attrs)


def code_inline(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """A backticked span, whose text is in `content` rather than in children."""
    cls, attrs = split_attributes(node)
    return code(cls=cls, attrs=attrs, children=node.content)


def paragraph(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    A paragraph, or only its content when markdown-it marks it hidden.

    A tight list's items hold hidden paragraphs, which is how `- one` renders as
    `<li>one</li>` rather than `<li><p>one</p></li>`.
    """
    if node.hidden:
        return children
    cls, attrs = split_attributes(node)
    return p(cls=cls, attrs=attrs, children=children)


HEADINGS: Mapping[str, ElementConstructor] = {"h1": h1, "h2": h2, "h3": h3, "h4": h4, "h5": h5, "h6": h6}


def heading(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """An ATX (`#`) or setext (underlined) heading, at the level markdown-it gave it."""
    cls, attrs = split_attributes(node)
    return HEADINGS[node.tag](cls=cls, attrs=attrs, children=children)


def image(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    An image, whose markdown description becomes its `alt` text.

    The description is parsed as inline markdown, so it arrives as children; an `alt`
    holds only text, so those are read for their text and the converted children are
    not used.
    """
    cls, attrs = split_attributes(node)
    return img(cls=cls, attrs={**attrs, "alt": plain_text(node)})


def list_item(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    A list item, opening with a disabled checkbox when it is a task (`- [x] done`).

    markdown-it marks a task item by putting `checked` in its `meta`, and leaves the
    checkbox to its renderer, so the tree has no node for it.
    """
    cls, attrs = split_attributes(node)
    if "checked" not in node.meta:
        return li(cls=cls, attrs=attrs, children=children)
    checkbox = input_(
        cls="task-list-item-checkbox",
        attrs={"type": "checkbox", "disabled": True, "checked": bool(node.meta["checked"])},
    )
    return li(cls=cls, attrs=attrs, children=[checkbox, " ", *children])


def fence(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    A fenced code block, classed `language-<name>` by the first word of its info string.

    The class is the one highlighters look for (highlight.js, Prism), and the rest of
    the info string is left for a site's own `fence` to read.
    """
    info = unescapeAll(node.info).strip()
    language = f"language-{info.split()[0]}" if info else None
    cls, attrs = split_attributes(node)
    return pre(children=code(cls=(cls, language), attrs=attrs, children=node.content))


def code_block(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """An indented code block, which has no info string and so no language."""
    cls, attrs = split_attributes(node)
    return pre(cls=cls, attrs=attrs, children=code(children=node.content))


def thematic_break(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """A `***` or `---` line."""
    cls, attrs = split_attributes(node)
    return hr(cls=cls, attrs=attrs)


def html_as_text(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    Raw HTML in the markdown, shown as the text it is rather than passed through.

    The default because the two ways to be wrong are not alike: HTML an author wrote
    showing up escaped is seen on the first page they open, while a visitor's HTML
    passed through verbatim is an injection hole that nothing reports.
    """
    return node.content


def html_block_as_text(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    A raw HTML block shown as the source it is, in a `pre` of its own.

    Bare text would run into whatever sits beside it, and a paragraph (what markdown-it
    writes with raw HTML disabled) collapses the block's line breaks, so a multi-line
    block reads as one run-on line of tags.
    """
    return pre(children=node.content.rstrip("\n"))


def html_verbatim(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """Raw HTML in the markdown, passed through unescaped, for markdown its site's author wrote."""
    return Markup(node.content)


def footnote_number(node: SyntaxTreeNode) -> str:
    """A footnote's number as a reader sees it, counting from one."""
    return str(node.meta["id"] + 1)


def footnote_reference_id(node: SyntaxTreeNode) -> str:
    """
    The `id` of one reference to a footnote, which the note's backlink points at.

    A note referenced more than once has a `subId` per later reference, so each one gets
    an `id` of its own.
    """
    sub_id = node.meta["subId"]
    number = footnote_number(node)
    return f"{number}:{sub_id}" if sub_id > 0 else number


def footnote_ref(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """A reference to a footnote (`[^1]`), as a superscript link to the note."""
    reference = footnote_reference_id(node)
    return sup(
        cls="footnote-ref",
        children=a(attrs={"href": f"#fn{footnote_number(node)}", "id": f"fnref{reference}"}, children=f"[{reference}]"),
    )


def footnote_block(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """Every footnote in the document, collected by markdown-it at its end."""
    return [hr(cls="footnotes-sep"), section(cls="footnotes", children=ol(cls="footnotes-list", children=children))]


def footnote(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """One footnote, with the `id` its references link to."""
    return li(cls="footnote-item", attrs={"id": f"fn{footnote_number(node)}"}, children=children)


def footnote_anchor(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    The link from a footnote back to where it was referenced.

    The arrow is followed by U+FE0E, which asks for the text glyph, so iOS does not
    draw it as an emoji.
    """
    return [
        " ",
        a(cls="footnote-backref", attrs={"href": f"#fnref{footnote_reference_id(node)}"}, children="\u21a9\ufe0e"),
    ]


# The default renderer for every node type `gfm()` produces, keyed by node type.
#
# Read-only, so that changing how one node renders is a merge into a mapping of your own
# (`{**RENDERERS, "table": striped_table}`) rather than an edit every other converter in
# the process would see. The defaults are named here so that a renderer of your own can
# delegate to one for the cases it does not handle.
RENDERERS: Mapping[str, Renderer] = MappingProxyType(
    {
        "inline": unwrapped,
        "text": text,
        "softbreak": softbreak,
        "hardbreak": hardbreak,
        "code_inline": code_inline,
        "em": partial(carrying_attributes, em),
        "strong": partial(carrying_attributes, strong),
        "s": partial(carrying_attributes, s),
        "link": partial(carrying_attributes, a),
        "image": image,
        "html_inline": html_as_text,
        "paragraph": paragraph,
        "heading": heading,
        "blockquote": partial(carrying_attributes, blockquote),
        "bullet_list": partial(carrying_attributes, ul),
        "ordered_list": partial(carrying_attributes, ol),
        "list_item": list_item,
        "fence": fence,
        "code_block": code_block,
        "hr": thematic_break,
        "html_block": html_block_as_text,
        "table": partial(carrying_attributes, table),
        "thead": partial(carrying_attributes, thead),
        "tbody": partial(carrying_attributes, tbody),
        "tr": partial(carrying_attributes, tr),
        "th": partial(carrying_attributes, th),
        "td": partial(carrying_attributes, td),
        "alert": partial(carrying_attributes, div),
        "alert_title": partial(carrying_attributes, p),
        "footnote_ref": footnote_ref,
        "footnote_block": footnote_block,
        "footnote": footnote,
        "footnote_anchor": footnote_anchor,
    }
)

# Renderers that pass raw HTML in the markdown through unescaped, for markdown its site's
# author wrote. Merge them over the defaults (`{**RENDERERS, **RAW_HTML}`) in the converter
# for that markdown only: an application that shows both an author's posts and its
# visitors' comments holds two converters, so which markdown is trusted is decided by
# which converter a call site uses, not by a flag threaded through one of them.
RAW_HTML: Mapping[str, Renderer] = MappingProxyType({"html_block": html_verbatim, "html_inline": html_verbatim})
