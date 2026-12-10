from __future__ import annotations

import pickle

import pytest
from markupsafe import Markup
from without_html import Node
from without_html import a
from without_html import div
from without_html import h2
from without_html import img
from without_html import link
from without_html import p
from without_html import source
from without_html import video
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import BrokenLink
from without_site import BrokenLinksError
from without_site import Layout
from without_site import check_links


def broken(
    pages: dict[str, Node], known: set[str] | None = None, layout: Layout = DIRECTORY_INDEX
) -> tuple[BrokenLink, ...]:
    """The links `check_links` reports, or none when it passes."""
    try:
        check_links(pages, known=pages.keys() if known is None else known, layout=layout)
    except BrokenLinksError as error:
        return error.links
    return ()


def test_a_site_whose_links_all_resolve_passes() -> None:
    pages: dict[str, Node] = {
        "/": div(children=[a(attrs={"href": "/posts/a/"}), a(attrs={"href": "posts/a/#intro"})]),
        "/posts/a/": [
            h2(attrs={"id": "intro"}),
            img(attrs={"src": "../../logo.svg"}),
            a(attrs={"href": "#top"}),
            a(attrs={"href": "#intro"}),
        ],
    }

    assert broken(pages, known={"/", "/posts/a/", "/logo.svg"}) == ()


def test_a_link_to_a_path_the_site_does_not_write_is_named() -> None:
    assert broken({"/": a(attrs={"href": "/missing/"})}) == (BrokenLink("/", "href", "/missing/", "no such path"),)


def test_a_relative_link_resolves_against_its_page() -> None:
    pages: dict[str, Node] = {"/posts/a/": a(attrs={"href": "../b/"}), "/b/": None}

    assert broken(pages) == (BrokenLink("/posts/a/", "href", "../b/", "no such path"),)


def test_an_asset_never_added_to_the_files_is_named() -> None:
    page = link(attrs={"rel": "stylesheet", "href": "/style.3f9a1c0b7d2e.css"})

    assert broken({"/": page}) == (BrokenLink("/", "href", "/style.3f9a1c0b7d2e.css", "no such path"),)


def test_a_fragment_must_name_an_element_on_its_target_page() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/#setup"}), "/guide/": h2(attrs={"id": "install"})}

    assert broken(pages) == (BrokenLink("/", "href", "/guide/#setup", "no element with id 'setup' on /guide/"),)


def test_a_fragment_can_name_an_anchor_by_its_name() -> None:
    assert broken({"/": [a(attrs={"name": "legacy"}), a(attrs={"href": "#legacy"})]}) == ()


@pytest.mark.parametrize("href", ["#", "#top", "#TOP", ""])
def test_links_to_the_top_of_the_page_need_no_element(href: str) -> None:
    assert broken({"/": a(attrs={"href": href})}) == ()


def test_a_link_uses_the_url_the_layout_serves_its_page_at() -> None:
    pages: dict[str, Node] = {"/": [a(attrs={"href": "/posts/a"}), a(attrs={"href": "/posts/a/"})], "/posts/a/": p()}

    assert broken(pages, layout=HTML_SUFFIX) == (BrokenLink("/", "href", "/posts/a/", "no such path"),)


def test_a_relative_link_resolves_against_the_url_its_page_is_served_at() -> None:
    pages: dict[str, Node] = {"/posts/a/": a(attrs={"href": "b#intro"}), "/posts/b/": h2(attrs={"id": "intro"})}

    assert broken(pages, layout=HTML_SUFFIX) == ()
    assert broken(pages) == (BrokenLink("/posts/a/", "href", "b#intro", "no such path"),)


def test_a_fragment_alone_refers_to_the_page_it_is_on_as_keyed() -> None:
    assert broken({"/100%25/": [h2(attrs={"id": "intro"}), a(attrs={"href": "#intro"})]}) == ()


def test_a_fragment_on_a_link_to_a_file_that_is_not_a_page_is_not_checked() -> None:
    assert broken({"/": a(attrs={"href": "/manual.pdf#page=3"})}, known={"/", "/manual.pdf"}) == ()


def test_a_link_is_percent_decoded_before_its_lookup() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/caf%C3%A9/#d%C3%A9but"}), "/café/": p(attrs={"id": "début"})}

    assert broken(pages) == ()


def test_a_query_is_ignored() -> None:
    assert broken({"/": a(attrs={"href": "/?page=2"})}) == ()


@pytest.mark.parametrize(
    "href",
    ["https://example.com/missing", "//cdn.example.com/x.js", "mailto:someone@example.com", "data:text/plain,hi"],
)
def test_external_links_are_not_checked(href: str) -> None:
    assert broken({"/": a(attrs={"href": href})}) == ()


def test_every_url_an_element_fetches_is_checked() -> None:
    page = video(attrs={"src": "/clip.webm", "poster": "/poster.png"}, children=source(attrs={"src": "/clip.mp4"}))

    assert {link.url for link in broken({"/": page})} == {"/clip.webm", "/poster.png", "/clip.mp4"}


@pytest.mark.parametrize(
    ("srcset", "urls"),
    [
        ("/a.png 1x,/b.png 2x , data:image/png;base64,iVBOR= 3x, /c.png, ", ["/a.png", "/b.png", "/c.png"]),
        ("/a.png 480w, /b.png 800w,/c.png 1200w", ["/a.png", "/b.png", "/c.png"]),
        ("/X,, /b.png 2x", ["/X", "/b.png"]),
        ("/a.png,/b.png", ["/a.png,/b.png"]),
    ],
)
def test_every_url_in_a_srcset_is_checked_and_a_data_url_stays_whole(srcset: str, urls: list[str]) -> None:
    assert [link.url for link in broken({"/": img(attrs={"srcset": srcset})})] == urls


def test_links_inside_markup_are_not_read() -> None:
    assert broken({"/": Markup('<a href="/missing/">raw</a>')}) == ()


def test_the_error_names_every_broken_link_in_its_message() -> None:
    pages: dict[str, Node] = {"/": [a(attrs={"href": "/x/"}), img(attrs={"src": "/y.png"})]}

    with pytest.raises(BrokenLinksError) as error:
        check_links(pages, known=pages.keys())

    assert str(error.value) == (
        "internal links that do not resolve:\n/: href='/x/' (no such path)\n/: src='/y.png' (no such path)"
    )


def test_the_error_survives_a_pickle_round_trip_with_its_links() -> None:
    error = BrokenLinksError((BrokenLink("/", "href", "/x/", "no such path"),))

    restored = pickle.loads(pickle.dumps(error))

    assert (restored.links, str(restored)) == (error.links, str(error))
