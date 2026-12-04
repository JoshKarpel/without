from __future__ import annotations

import dataclasses

import pytest
from without_html import Element
from without_html import VoidElement
from without_html import div
from without_html import img
from without_html.nodes import slot_setter

# Elements are values: frozen, compared and hashed by content, so a subtree can key a
# cache. The element types write their own `__init__` to make construction cheap, and
# these pin that it still produces the value the dataclass declares.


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


def test_a_slot_setter_refuses_a_name_that_is_not_a_slot() -> None:
    with pytest.raises(TypeError, match=r"Element\.with_children is not a slot"):
        slot_setter(Element, "with_children")


def test_dataclasses_replace_builds_a_changed_copy() -> None:
    element = Element("section", (("id", "runs"),), ("text",))
    assert dataclasses.replace(element, tag="article") == Element("article", (("id", "runs"),), ("text",))
