"""
Reading a built tree: its elements, an element's attribute values, and its text.

The counterpart to `nodes`, for code above this layer that inspects a tree rather than
building one (a link checker, a search index, a test). It lives here, and not with
those callers, because only this package knows the stored form it has to undo:
attribute values are escaped when an element is built, while text children are kept
raw and escaped when rendered. Reading is not transforming; a function that rebuilds a
tree belongs to the layer that knows why.
"""

from __future__ import annotations

from collections.abc import Iterator
from html.parser import HTMLParser

from markupsafe import Markup

from without_html.markup import SupportsHtml
from without_html.nodes import RAW_TEXT_TAGS
from without_html.nodes import AnyElement
from without_html.nodes import Child
from without_html.nodes import Element
from without_html.nodes import Node
from without_html.nodes import VoidElement
from without_html.nodes import children_of


def elements_in(node: Node) -> Iterator[AnyElement]:
    """
    Every element in `node`, in document order (each element before its children).

    ```python
    headings = [e for e in elements_in(page) if e.tag in ("h2", "h3")]
    ```

    Markup supplied as `Markup` or another `SupportsHtml` is opaque, so elements written
    inside it are not found: the tree holds a string there, not elements. The walk keeps
    its own stack, so a tree of any depth is read without recursion.
    """
    stack: list[Child] = list(children_of(node))
    stack.reverse()
    while stack:
        item = stack.pop()
        if isinstance(item, Element):
            yield item
            stack.extend(reversed(item.children))
        elif isinstance(item, VoidElement):
            yield item


def attribute(element: AnyElement, name: str) -> str | None:
    """
    The value of the attribute `name` on `element`, as it was given, or `None` if absent.

    An element stores its attribute values escaped, so reading the field directly gives
    `&amp;` where the link has `&`; this undoes that. A bare attribute (`disabled`) reads
    as `""`, the way the DOM's `getAttribute` reports one, and the classes `cls` set read
    under `"class"`. Names match case-insensitively, as an HTML parser matches them, and
    the first of two spellings wins, as it does in a browser.
    """
    wanted = name.lower()
    for given, value in element.attributes:
        if given.lower() == wanted:
            return "" if value is None else unescaped_attribute(value)
    return None


def unescaped_attribute(value: str) -> str:
    """
    Undo `escape_attribute`, exactly.

    `&amp;` is replaced last, so an escaped entity such as `&amp;lt;` comes back as the
    `&lt;` that was written rather than as `<`. A stored value is only ever produced by
    `escape_attribute`, so every `&` in one begins an entity it wrote, and this is its
    inverse rather than a general HTML entity decoder.
    """
    if "&" not in value:
        return value
    return (
        value.replace("&#39;", "'")
        .replace("&#34;", '"')
        .replace("&gt;", ">")
        .replace("&lt;", "<")
        .replace("&amp;", "&")
    )


def text_of(node: Node) -> str:
    """
    The text in `node`, concatenated in document order, the way the DOM's `textContent` is.

    ```python
    text_of(h2(children=["The ", code(children="render"), " function"]))  # "The render function"
    ```

    A string child is its own text. Markup supplied as `Markup` or another `SupportsHtml`
    is parsed for its text, with entities decoded and comments left out, so a raw HTML
    block from a markdown converter reads the way the browser shows it. The content of a
    `<script>` or `<style>` is included as written, as `textContent` includes it; a
    caller indexing what a reader sees leaves those elements out first.
    """
    out: list[str] = []
    stack: list[tuple[Child, bool]] = [(child, False) for child in reversed(children_of(node))]
    while stack:
        item, is_raw_text = stack.pop()
        if isinstance(item, Element):
            raw = item.tag in RAW_TEXT_TAGS
            stack.extend((child, raw) for child in reversed(item.children))
        elif is_raw_text and isinstance(item, Markup):
            out.append(str(item))
        elif isinstance(item, SupportsHtml):
            out.append(text_in_markup(item.__html__()))
        elif isinstance(item, str):
            out.append(item)
    return "".join(out)


def text_in_markup(markup: str) -> str:
    """The text a browser would show for `markup`, by the standard library's HTML parser."""
    parser = TextCollector()
    parser.feed(markup)
    parser.close()
    return "".join(parser.text)


class TextCollector(HTMLParser):
    """An HTML parser that keeps the text between tags and drops the tags and comments."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []

    def handle_data(self, data: str) -> None:
        """Keep a run of text, with its character references already decoded."""
        self.text.append(data)
