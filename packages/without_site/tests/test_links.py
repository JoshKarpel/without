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
from without_site import Redirect
from without_site import check_links
from without_site import check_reachable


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


def test_a_broken_link_is_named_on_every_page_it_is_on() -> None:
    pages: dict[str, Node] = {
        "/": a(attrs={"href": "/x/"}),
        "/a/": p(children=[a(attrs={"href": "/x/"}), a(attrs={"href": "/x/"})]),
    }

    assert broken(pages) == (
        BrokenLink("/", "href", "/x/", "no such path"),
        BrokenLink("/a/", "href", "/x/", "no such path"),
        BrokenLink("/a/", "href", "/x/", "no such path"),
    )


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


def broken_with(
    pages: dict[str, Node], redirects: list[Redirect], known: set[str] | None = None
) -> tuple[BrokenLink, ...]:
    """The links `check_links` reports for `pages` with `redirects`, or none when it passes."""
    try:
        check_links(pages, known=pages.keys() if known is None else known, redirects=redirects)
    except BrokenLinksError as error:
        return error.links
    return ()


def test_a_link_to_a_redirects_source_resolves_through_it() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/"}), "/without-site/": None}

    assert broken_with(pages, [Redirect("/guide/", "/without-site/")]) == ()


def test_a_link_to_a_redirect_whose_target_does_not_resolve_is_named_with_the_redirect() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/"})}

    assert broken_with(pages, [Redirect("/guide/", "/missing/")]) == (
        BrokenLink("/guide/", "redirect", "/missing/", "no such path"),
        BrokenLink("/", "href", "/guide/", "no such path"),
    )


def test_a_links_fragment_is_checked_on_the_redirects_target() -> None:
    pages: dict[str, Node] = {
        "/": [a(attrs={"href": "/guide/#usage"}), a(attrs={"href": "/guide/#missing"})],
        "/new/": h2(attrs={"id": "usage"}),
    }

    assert broken_with(pages, [Redirect("/guide/", "/new/")]) == (
        BrokenLink("/", "href", "/guide/#missing", "no element with id 'missing' on /new/"),
    )


def test_a_redirect_targets_fragment_replaces_the_links() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/#missing"}), "/new/": h2(attrs={"id": "usage"})}

    assert broken_with(pages, [Redirect("/guide/", "/new/#usage")]) == ()


def test_a_redirect_targets_own_fragment_is_checked() -> None:
    pages: dict[str, Node] = {"/": None, "/new/": h2(attrs={"id": "usage"})}

    assert broken_with(pages, [Redirect("/guide/", "/new/#missing")]) == (
        BrokenLink("/guide/", "redirect", "/new/#missing", "no element with id 'missing' on /new/"),
    )


def test_a_redirect_targets_query_is_not_part_of_the_lookup() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/"}), "/new/": None}

    assert broken_with(pages, [Redirect("/guide/", "/new/?tab=api")]) == ()


def test_a_redirect_off_the_site_resolves() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/#usage"})}

    assert broken_with(pages, [Redirect("/guide/", "https://example.com/guide/")]) == ()


def test_a_redirect_whose_target_redirects_again_is_named_and_so_is_a_link_to_it() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/a/"}), "/c/": None}

    assert broken_with(pages, [Redirect("/a/", "/b/"), Redirect("/b/", "/c/")]) == (
        BrokenLink("/a/", "redirect", "/b/", "it redirects again"),
        BrokenLink("/", "href", "/a/", "it redirects again"),
    )


def test_a_redirect_from_a_url_the_site_serves_is_named_since_it_would_hide_the_file() -> None:
    pages: dict[str, Node] = {"/": None, "/guide/": None}

    assert broken_with(pages, [Redirect("/guide/", "/")]) == (
        BrokenLink("/guide/", "redirect", "/", "its source is the URL of /guide/, which the redirect hides"),
    )


def test_a_redirect_is_matched_after_a_relative_link_is_resolved_and_decoded() -> None:
    pages: dict[str, Node] = {"/posts/": a(attrs={"href": "../g%75ide/"}), "/new/": None}

    assert broken_with(pages, [Redirect("/guide/", "/new/")]) == ()


def unreached(
    pages: dict[str, Node],
    paths: list[str],
    roots: list[str],
    redirects: list[Redirect] | None = None,
    layout: Layout = DIRECTORY_INDEX,
) -> str | None:
    """The message `check_reachable` raises, or `None` when every path is reached."""
    try:
        check_reachable(pages, paths, roots=roots, layout=layout, redirects=redirects or [])
    except ValueError as error:
        return str(error)
    return None


def test_every_path_a_chain_of_links_reaches_from_a_root_passes() -> None:
    pages: dict[str, Node] = {
        "/": a(attrs={"href": "/posts/"}),
        "/posts/": a(attrs={"href": "a/"}),
        "/posts/a/": [img(attrs={"src": "photo.jpg"}), a(attrs={"href": "/"})],
    }

    assert unreached(pages, ["/", "/posts/", "/posts/a/", "/posts/a/photo.jpg"], roots=["/"]) is None


def test_every_path_no_link_reaches_is_named_in_the_sites_order() -> None:
    pages: dict[str, Node] = {
        "/": a(attrs={"href": "/posts/"}),
        "/posts/": None,
        "/drafts/": a(attrs={"href": "/drafts/b/"}),
        "/drafts/b/": img(attrs={"src": "chart.svg"}),
    }
    paths = ["/", "/drafts/", "/posts/", "/drafts/b/", "/drafts/b/chart.svg", "/old.png"]

    assert unreached(pages, paths, roots=["/"]) == (
        "paths no link reaches from the roots: /drafts/, /drafts/b/, /drafts/b/chart.svg, /old.png"
    )


def test_a_root_is_reached_whether_or_not_it_is_a_page() -> None:
    pages: dict[str, Node] = {"/": None, "/404/": a(attrs={"href": "/"})}

    assert unreached(pages, ["/", "/404/", "/robots.txt"], roots=["/robots.txt", "/404/"]) is None


def test_a_root_that_is_not_among_the_paths_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^roots that are not among the site's paths: /sitemap\.xml, /feed\.xml$"):
        check_reachable({"/": None}, ["/"], roots=["/", "/sitemap.xml", "/feed.xml"])


def test_a_link_through_a_redirect_reaches_its_target() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "/guide/"}), "/new/": None}

    assert unreached(pages, ["/", "/new/"], roots=["/"], redirects=[Redirect("/guide/", "/new/")]) is None


def test_a_redirect_nothing_links_to_reaches_nothing() -> None:
    pages: dict[str, Node] = {"/": None, "/new/": None}

    assert unreached(pages, ["/", "/new/"], roots=["/"], redirects=[Redirect("/guide/", "/new/")]) == (
        "paths no link reaches from the roots: /new/"
    )


def test_links_off_the_site_and_links_that_do_not_resolve_reach_nothing() -> None:
    pages: dict[str, Node] = {
        "/": [a(attrs={"href": "https://example.com/b/"}), a(attrs={"href": "/missing/"}), a(attrs={"href": "/off/"})],
        "/b/": None,
    }

    assert unreached(pages, ["/", "/b/"], roots=["/"], redirects=[Redirect("/off/", "https://example.com/")]) == (
        "paths no link reaches from the roots: /b/"
    )


def test_links_are_followed_at_the_urls_the_layout_serves() -> None:
    pages: dict[str, Node] = {"/": a(attrs={"href": "posts/a"}), "/posts/a/": a(attrs={"href": "b"}), "/posts/b/": None}

    assert unreached(pages, ["/", "/posts/a/", "/posts/b/"], roots=["/"], layout=HTML_SUFFIX) is None


def test_a_page_linked_from_several_pages_is_walked_once() -> None:
    walked: list[str] = []

    class Counted(dict[str, Node]):
        def __getitem__(self, key: str) -> Node:
            walked.append(key)
            return super().__getitem__(key)

    pages = Counted(
        {
            "/": [a(attrs={"href": "/a/"}), a(attrs={"href": "/b/"})],
            "/a/": a(attrs={"href": "/b/"}),
            "/b/": a(attrs={"href": "/a/"}),
        }
    )

    check_reachable(pages, ["/", "/a/", "/b/"], roots=["/"])

    assert sorted(walked) == ["/", "/a/", "/b/"]
