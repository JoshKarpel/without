from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from markupsafe import Markup
from without_html import a
from without_html import attribute
from without_html import br
from without_html import code
from without_html import div
from without_html import elements_in
from without_html import h2
from without_html import img
from without_html import input_
from without_html import li
from without_html import p
from without_html import script
from without_html import text_of
from without_html import ul

from .helpers import Spacer
from .helpers import Widget

# Text heavy in the characters attribute escaping rewrites, so the round trip is
# exercised on them rather than on text that never needed escaping.
ESCAPED_TEXT = st.text(st.sampled_from("<>&\"'#;ampltg3 ")) | st.text()


def test_elements_are_found_in_document_order() -> None:
    page = div(attrs={"id": "page"}, children=[h2(children="Title"), ul(children=[li(children="one"), li()]), br()])

    assert [element.tag for element in elements_in(page)] == ["div", "h2", "ul", "li", "li", "br"]


def test_elements_are_found_across_a_sequence_of_roots() -> None:
    assert [element.tag for element in elements_in([p(), None, "text", br()])] == ["p", "br"]


def test_elements_inside_markup_are_not_found() -> None:
    assert [element.tag for element in elements_in(div(children=Markup("<p>opaque</p>")))] == ["div"]


def test_element_subclasses_are_found() -> None:
    assert [element.tag for element in elements_in(Widget("x-widget", (), (Spacer("x-spacer"),)))] == [
        "x-widget",
        "x-spacer",
    ]


def test_a_tree_deeper_than_the_recursion_limit_is_walked() -> None:
    page = p(children="deepest")
    for _ in range(5000):
        page = div(children=page)

    assert sum(1 for _ in elements_in(page)) == 5001
    assert text_of(page) == "deepest"


@given(ESCAPED_TEXT)
def test_an_attribute_reads_back_as_it_was_given(value: str) -> None:
    assert attribute(a(attrs={"href": value}), "href") == value


def test_an_absent_attribute_is_none() -> None:
    assert attribute(img(attrs={"src": "/a.png"}), "alt") is None


def test_a_bare_attribute_reads_as_empty() -> None:
    assert attribute(input_(attrs={"disabled": True}), "disabled") == ""


def test_classes_read_under_class() -> None:
    assert attribute(div(cls=("card", None, "wide")), "class") == "card wide"


def test_a_numeric_attribute_reads_as_its_text() -> None:
    assert attribute(div(attrs={"tabindex": 3}), "tabindex") == "3"


def test_attribute_names_match_case_insensitively() -> None:
    assert attribute(div(attrs={"Data-Id": "seven"}), "data-id") == "seven"


def test_the_first_of_two_spellings_wins_as_in_a_browser() -> None:
    assert attribute(div(attrs={"ID": "first", "id": "second"}), "id") == "first"


def test_text_is_concatenated_in_document_order() -> None:
    heading = h2(children=["The ", code(children="render"), " function", br(), None])

    assert text_of(heading) == "The render function"


def test_text_keeps_characters_rendering_would_escape() -> None:
    assert text_of(p(children="a < b & c")) == "a < b & c"


def test_text_in_markup_is_parsed_with_entities_decoded_and_comments_dropped() -> None:
    assert text_of(div(children=Markup("<p>a &amp; <b>b</b></p><!-- note -->"))) == "a & b"


def test_markup_outside_any_element_is_parsed_too() -> None:
    assert text_of([Markup("<b>a</b> &amp;"), " b"]) == "a & b"


def test_text_in_an_object_that_renders_itself_is_parsed() -> None:
    class Badge:
        def __html__(self) -> str:
            return "<span>&lt;new&gt;</span>"

    assert text_of(p(children=["tag ", Badge()])) == "tag <new>"


@pytest.mark.parametrize("source", ["if (a < b && c) {}", "x &amp; y"])
def test_script_content_is_its_text_as_written(source: str) -> None:
    assert text_of(div(children=[script(children=Markup(source)), "after"])) == f"{source}after"
