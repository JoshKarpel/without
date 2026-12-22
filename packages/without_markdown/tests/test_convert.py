from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.tree import SyntaxTreeNode
from markupsafe import Markup
from mdit_py_plugins.attrs import attrs_block_plugin
from mdit_py_plugins.dollarmath import dollarmath_plugin
from without_html import Child
from without_html import Node
from without_html import em
from without_html import hr
from without_html import pre
from without_html import render
from without_html import table
from without_markdown import MAX_DEPTH
from without_markdown import RAW_HTML
from without_markdown import RENDERERS
from without_markdown import Document
from without_markdown import Renderer
from without_markdown import converter
from without_markdown import gfm

from .helpers import tree_depth


def rendered(source: str, renderers: dict[str, Renderer] | None = None) -> str:
    """`source` converted with `renderers` (the defaults when `None`) and rendered to a string."""
    convert = converter() if renderers is None else converter(renderers)
    return render(convert(source).body)


def test_front_matter_is_returned_as_raw_text() -> None:
    document = converter()('---\ntitle = "Hello"\ntags = ["a"]\n---\n# Body')

    assert document.front_matter == 'title = "Hello"\ntags = ["a"]'


def test_front_matter_is_not_part_of_the_body() -> None:
    document = converter()("---\ntitle = 'Hello'\n---\nbody text")

    assert render(document.body) == "<p>body text</p>"


def test_a_document_without_front_matter_has_none() -> None:
    assert converter()("# Only a heading").front_matter is None


def test_a_document_is_a_hashable_value() -> None:
    convert = converter()
    source = "---\nk = 1\n---\n- a *list*\n\n| t |\n|---|\n| 1 |"

    assert hash(convert(source)) == hash(convert(source))
    assert convert(source) == convert(source)


def test_an_empty_document_has_an_empty_body() -> None:
    assert converter()("") == Document(front_matter=None, body=())


@pytest.mark.security("a visitor's raw HTML renders as text unless the converter opts into passing it through")
def test_raw_html_is_escaped_by_default() -> None:
    html = rendered("<script>alert(1)</script>\n\ninline <img src=x onerror=alert(2)>")

    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "inline &lt;img src=x onerror=alert(2)&gt;" in html


def test_each_escaped_html_block_is_preformatted_on_its_own() -> None:
    assert rendered("<div>a</div>\n\n<div>\nb\n</div>") == (
        "<pre>&lt;div&gt;a&lt;/div&gt;</pre><pre>&lt;div&gt;\nb\n&lt;/div&gt;</pre>"
    )


@pytest.mark.parametrize(
    ("source", "html"),
    [
        ("<div>\nX\n\nafter", "<pre>&lt;div&gt;\nX</pre><p>after</p>"),
        ("<div>\nX  \n\nafter", "<pre>&lt;div&gt;\nX  </pre><p>after</p>"),
    ],
    ids=["final line's text", "final line's trailing spaces"],
)
def test_an_escaped_html_block_drops_only_its_final_newline(source: str, html: str) -> None:
    assert rendered(source) == html


def test_raw_html_passes_through_with_the_raw_html_renderers() -> None:
    html = rendered('<div class="note">\n\nblock\n\n</div>\n\ninline <b>bold</b>', {**RENDERERS, **RAW_HTML})

    assert html == '<div class="note">\n<p>block</p></div>\n<p>inline <b>bold</b></p>'


@pytest.mark.security("a javascript: URL in a markdown link never becomes an href")
def test_a_javascript_link_is_not_a_link() -> None:
    html = rendered("[click](javascript:alert(1))")

    assert "href" not in html


@pytest.mark.parametrize(
    ("source", "html"),
    [
        ("see [www.a.example](/to)", '<p>see <a href="/to">www.a.example</a></p>'),
        ("[see www.a.example ok](/to)", '<p><a href="/to">see www.a.example ok</a></p>'),
        ("[*www.a.example*](/to)", '<p><a href="/to"><em>www.a.example</em></a></p>'),
        ("[(www.a.example)](/to)", '<p><a href="/to">(www.a.example)</a></p>'),
        ("![see www.a.example](/i.png)", '<p><img src="/i.png" alt="see www.a.example"></p>'),
    ],
    ids=["after text", "among words", "emphasized", "parenthesized", "image description"],
)
@pytest.mark.security("a bare URL in a visitor's link text cannot hang the parser")
def test_a_bare_url_in_link_text_is_only_text(source: str, html: str) -> None:
    assert rendered(source) == html


def test_a_merged_renderer_replaces_the_default_for_its_node_type() -> None:
    striped: Renderer = lambda node, children: table(cls="striped", children=children)  # noqa: E731

    html = rendered("| a |\n|---|\n| 1 |", {**RENDERERS, "table": striped})

    assert html.startswith('<table class="striped"><thead>')


def test_a_renderer_can_delegate_to_the_default_for_cases_it_does_not_handle() -> None:
    def fence(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
        if node.info.strip() == "mermaid":
            return pre(cls="mermaid", children=node.content)
        return RENDERERS["fence"](node, children)

    html = rendered("```mermaid\ngraph TD\n```\n\n```py\nx\n```", {**RENDERERS, "fence": fence})

    assert html == '<pre class="mermaid">graph TD\n</pre><pre><code class="language-py">x\n</code></pre>'


def test_a_renderer_returning_a_sequence_puts_each_item_in_the_nodes_place() -> None:
    def doubled(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
        return [em(children=children), hr()]

    html = rendered("*a*", {**RENDERERS, "em": doubled})

    assert html == "<p><em>a</em><hr></p>"


def test_a_renderer_returning_an_iterator_is_flattened_too() -> None:
    def spread(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Iterator[Child]:
        return iter([node.content, "!"])

    html = rendered("hi", {**RENDERERS, "text": spread})

    assert html == "<p>hi!</p>"


def test_a_renderer_returning_none_drops_the_node() -> None:
    html = rendered("before\n\n***\n\nafter", {**RENDERERS, "hr": lambda node, children: None})

    assert html == "<p>before</p><p>after</p>"


def test_a_renderer_returning_markup_places_it_verbatim() -> None:
    html = rendered("*a*", {**RENDERERS, "em": lambda node, children: Markup("<i>it</i>")})

    assert html == "<p><i>it</i></p>"


def test_a_node_type_without_a_renderer_raises_naming_it() -> None:
    convert = converter(RENDERERS, gfm().use(dollarmath_plugin))

    with pytest.raises(LookupError, match="'math_inline'"):
        convert("costs $x^2$")


def test_renderers_are_copied_when_the_converter_is_made() -> None:
    renderers = dict(RENDERERS)
    convert = converter(renderers)
    renderers["text"] = lambda node, children: "changed"

    assert render(convert("original").body) == "<p>original</p>"


def test_the_default_renderers_cannot_be_changed_in_place() -> None:
    with pytest.raises(TypeError):
        RENDERERS["text"] = lambda node, children: "changed"  # type: ignore[index]


def test_each_gfm_parser_is_a_new_instance() -> None:
    assert gfm() is not gfm()


def test_a_parser_plugin_that_sets_attributes_reaches_the_html() -> None:
    convert = converter(RENDERERS, gfm().use(attrs_block_plugin))

    html = render(convert("{#intro .lead .wide data-n=3}\nHello").body)

    assert html == '<p class="lead wide" id="intro" data-n="3">Hello</p>'


def marked(md: MarkdownIt) -> None:
    """A parser plugin that sets a class and a `data-m` attribute on every token that opens or is an element."""

    def mark(state: StateCore) -> None:
        tokens = list(state.tokens)
        while tokens:
            token = tokens.pop()
            if token.nesting >= 0 and token.tag:
                token.attrJoin("class", "m")
                token.attrSet("data-m", 1)
            tokens.extend(token.children or ())

    md.core.ruler.push("mark", mark)


@pytest.mark.parametrize(
    ("source", "html"),
    [
        ("# T", '<h1 class="m" data-m="1">T</h1>'),
        ("***", '<hr class="m" data-m="1">'),
        ("`x`", '<p class="m" data-m="1"><code class="m" data-m="1">x</code></p>'),
        ("    code", '<pre class="m" data-m="1"><code>code\n</code></pre>'),
        ("```py\nx\n```", '<pre><code class="m language-py" data-m="1">x\n</code></pre>'),
        ("![a](/i.png)", '<p class="m" data-m="1"><img class="m" src="/i.png" alt="a" data-m="1"></p>'),
        (
            "- one\n- [x] two",
            '<ul class="contains-task-list m" data-m="1"><li class="m" data-m="1">one</li>'
            '<li class="task-list-item m" data-m="1">'
            '<input class="task-list-item-checkbox" type="checkbox" disabled checked> two</li></ul>',
        ),
        ("a  \nb", '<p class="m" data-m="1">a<br class="m" data-m="1">b</p>'),
        (
            "*e* [l](/l)",
            '<p class="m" data-m="1"><em class="m" data-m="1">e</em> <a class="m" href="/l" data-m="1">l</a></p>',
        ),
    ],
    ids=[
        "heading",
        "thematic break",
        "inline code",
        "indented code",
        "fence",
        "image",
        "list items",
        "hard break",
        "inline elements",
    ],
)
def test_attributes_a_parser_plugin_sets_reach_every_element_a_token_becomes(source: str, html: str) -> None:
    assert render(converter(RENDERERS, gfm().use(marked))(source).body) == html


def test_attribute_values_that_are_not_strings_render_as_html_writes_them() -> None:
    def typed(md: MarkdownIt) -> None:
        def set_values(state: StateCore) -> None:
            state.tokens[0].attrSet("data-f", 1.5)
            state.tokens[0].attrSet("data-b", True)

        md.core.ruler.push("typed", set_values)

    assert render(converter(RENDERERS, gfm().use(typed))("x").body) == '<p data-f="1.5" data-b>x</p>'


def test_footnote_references_and_backlinks_link_each_reference_by_its_own_id() -> None:
    html = rendered("x[^1] y[^1]\n\n[^1]: n")

    assert html == (
        '<p>x<sup class="footnote-ref"><a href="#fn1" id="fnref1">[1]</a></sup>'
        ' y<sup class="footnote-ref"><a href="#fn1" id="fnref1:1">[1:1]</a></sup></p>'
        '<hr class="footnotes-sep"><section class="footnotes"><ol class="footnotes-list">'
        '<li class="footnote-item" id="fn1"><p>n'
        ' <a class="footnote-backref" href="#fnref1">\u21a9\ufe0e</a>'
        ' <a class="footnote-backref" href="#fnref1:1">\u21a9\ufe0e</a></p></li>'
        "</ol></section>"
    )


def test_an_images_alt_text_keeps_inline_code() -> None:
    html = rendered("![the `render` function](/r.png)")

    assert html == '<p><img src="/r.png" alt="the render function"></p>'


@pytest.mark.parametrize(
    ("source", "html"),
    [
        ("```py extra\nx\n```", '<pre><code class="language-py">x\n</code></pre>'),
        ("```\nx\n```", "<pre><code>x\n</code></pre>"),
        ("``` c\\+\\+\nx\n```", '<pre><code class="language-c++">x\n</code></pre>'),
    ],
    ids=["first word of the info string", "no info string", "escapes in the info string"],
)
def test_a_fence_is_classed_by_its_language(source: str, html: str) -> None:
    assert rendered(source) == html


def test_a_fence_keeps_attributes_a_plugin_set_beside_its_language() -> None:
    convert = converter(RENDERERS, gfm().use(attrs_block_plugin))

    html = render(convert("{.numbered}\n```py\nx\n```").body)

    assert html == '<pre><code class="numbered language-py">x\n</code></pre>'


def test_a_task_item_opens_with_a_disabled_checkbox_checked_as_written() -> None:
    html = rendered("- [x] done\n- [ ] todo")

    assert html == (
        '<ul class="contains-task-list">'
        '<li class="task-list-item"><input class="task-list-item-checkbox" type="checkbox" disabled checked> done</li>'
        '<li class="task-list-item"><input class="task-list-item-checkbox" type="checkbox" disabled> todo</li>'
        "</ul>"
    )


def test_a_document_nesting_past_the_bound_is_refused() -> None:
    with pytest.raises(ValueError, match=f"more than {MAX_DEPTH} levels"):
        converter()("*" * 5000 + "deep" + "*" * 5000)


def test_the_bound_counts_depth_the_way_the_tree_nests() -> None:
    parser = gfm()
    convert = converter(RENDERERS, parser)
    # Stars around a word nest emphasis about one level per two stars, so this range
    # crosses the bound with documents on both sides of it. A paragraph closes before
    # the deep one, so a closing token has to give back exactly the level it took.
    quoted = "> " * 15
    sources = [
        f"{quoted}a\n{quoted.rstrip()}\n{quoted}{'*' * stars}x{'*' * stars}"
        for stars in range(2 * MAX_DEPTH - 60, 2 * MAX_DEPTH - 20)
    ]
    depths = {source: tree_depth(SyntaxTreeNode(parser.parse(source))) for source in sources}
    assert min(depths.values()) <= MAX_DEPTH < max(depths.values())

    for source, depth in depths.items():
        if depth <= MAX_DEPTH:
            render(convert(source).body)
        else:
            with pytest.raises(ValueError, match="levels deep"):
                convert(source)


def test_an_images_alt_text_keeps_line_breaks_and_drops_emphasis() -> None:
    html = rendered("![two\nlines, *one* stressed  \nthree](/r.png)")

    assert html == '<p><img src="/r.png" alt="two\nlines, one stressed\nthree"></p>'


@dataclass(frozen=True)
class Badge:
    """Something that renders itself, the way a component from another HTML library does."""

    label: str

    def __html__(self) -> str:
        return f"<span class=badge>{self.label}</span>"


def test_a_renderer_returning_an_object_that_renders_itself_places_it() -> None:
    html = rendered("*new*", {**RENDERERS, "em": lambda node, children: Badge("new")})

    assert html == "<p><span class=badge>new</span></p>"
