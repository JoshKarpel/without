from __future__ import annotations

import dataclasses

import pytest
from without_html import Element
from without_html import VoidElement
from without_html import div
from without_html import img

# Elements are values: frozen, compared and hashed by content, so a subtree can key a
# cache. These pin that contract, so a change to how the element types are declared
# (a faster `__init__`, say) cannot quietly give it up.


@pytest.mark.parametrize(
    ("element", "field"),
    [
        (Element("section", (("id", "runs"),), ("text",)), "children"),
        (VoidElement("hr", (("id", "rule"),)), "attributes"),
    ],
)
def test_an_element_refuses_assignment(element: Element | VoidElement, field: str) -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(element, field, ())


def test_each_argument_lands_in_its_own_field() -> None:
    element = Element("section", (("id", "runs"),), ("text",))
    assert (element.tag, element.attributes, element.children) == ("section", (("id", "runs"),), ("text",))


def test_a_void_elements_arguments_land_in_their_own_fields() -> None:
    element = VoidElement("hr", (("id", "rule"),))
    assert (element.tag, element.attributes) == ("hr", (("id", "rule"),))


def test_omitted_fields_take_their_declared_defaults() -> None:
    assert (Element("section").attributes, Element("section").children, VoidElement("hr").attributes) == ((), (), ())


def test_elements_built_separately_from_the_same_content_are_equal_and_hash_alike() -> None:
    first = div(cls="card", children=[img(attrs={"src": "/a.png"}), "caption"])
    second = div(cls="card", children=[img(attrs={"src": "/a.png"}), "caption"])
    assert first == second
    assert hash(first) == hash(second)


def test_dataclasses_replace_builds_a_changed_copy() -> None:
    element = Element("section", (("id", "runs"),), ("text",))
    assert dataclasses.replace(element, tag="article") == Element("article", (("id", "runs"),), ("text",))
