from __future__ import annotations

from html.parser import HTMLParser

from markdown_it.tree import SyntaxTreeNode

# One parsed piece of HTML: a start tag with its attributes sorted, an end tag, or a
# run of text with its whitespace collapsed.
type Event = tuple[str, ...] | tuple[str, str, tuple[tuple[str, str], ...]]


class Events(HTMLParser):
    """
    Reads HTML into the events a browser would build a tree from.

    For comparing two renderings that serialize the same tree differently: markdown-it
    writes `<br />` and a newline after every block, `without-html` writes `<br>` and
    none, and the order of attributes is each renderer's own. Whitespace-only text is
    dropped and other text has its whitespace collapsed, so a difference inside a
    `<pre>` that is only whitespace would not show; the fixtures keep code blocks to
    content that differs in more than that.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[Event] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.events.append(("start", tag, tuple(sorted((name, value or "") for name, value in attrs))))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        self.events.append(("end", tag))

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.events.append(("text", " ".join(data.split())))

    def handle_comment(self, data: str) -> None:
        self.events.append(("comment", data))


def html_events(html: str) -> list[Event]:
    """The events `html` parses into."""
    reader = Events()
    reader.feed(html)
    reader.close()
    return reader.events


def tree_depth(node: SyntaxTreeNode) -> int:
    """How many levels `node`'s tree nests below it, counted the way the converter's bound counts them."""
    return max((1 + tree_depth(child) for child in node.children), default=0)
