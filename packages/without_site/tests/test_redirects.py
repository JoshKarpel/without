from __future__ import annotations

import re

import pytest
from without_site import HTML_SUFFIX
from without_site import MAX_REDIRECT_LINE
from without_site import MAX_REDIRECTS
from without_site import Redirect
from without_site import check_preserved
from without_site import redirects_file


def test_each_redirect_is_a_line_of_source_target_and_status() -> None:
    redirects = [Redirect("/guide/", "/without-site/"), Redirect("/docs/", "https://example.com/docs/", 302)]

    assert redirects_file(redirects) == b"/guide/ /without-site/ 301\n/docs/ https://example.com/docs/ 302\n"


def test_a_redirect_moves_permanently_unless_told_otherwise() -> None:
    assert Redirect("/a/", "/b/").status == 301


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_every_redirect_status_is_accepted(status: int) -> None:
    assert Redirect("/a/", "/b/", status).status == status


@pytest.mark.parametrize(
    "target", ["/b/", "/b/#usage", "/b/?tab=api", "/", "http://example.com", "https://example.com/b"]
)
def test_a_target_is_a_path_on_the_site_or_an_absolute_url(target: str) -> None:
    assert Redirect("/a/", target).target == target


@pytest.mark.parametrize(
    ("source", "target", "status", "message"),
    [
        ("a/", "/b/", 301, "a redirect's source is a URL path starting with '/': 'a/'"),
        ("/a/*", "/b/", 301, "a redirect's source names one URL, with no '*': '/a/*'"),
        (
            "/posts/:slug",
            "/b/",
            301,
            "a redirect's source holds no ':name', which the host reads as a placeholder: '/posts/:slug'",
        ),
        (
            "/a/?b",
            "/b/",
            301,
            "a redirect's source holds only characters a browser sends without percent-encoding, "
            "since how a host matches an encoded one is undocumented: '/a/?b'",
        ),
        (
            "/a/#b",
            "/b/",
            301,
            "a redirect's source holds only characters a browser sends without percent-encoding, "
            "since how a host matches an encoded one is undocumented: '/a/#b'",
        ),
        (
            "/café/",
            "/b/",
            301,
            "a redirect's source holds only characters a browser sends without percent-encoding, "
            "since how a host matches an encoded one is undocumented: '/café/'",
        ),
        ("/a/", "b/", 301, "a redirect's target is a path or an http or https URL: 'b/'"),
        (
            "/a/",
            "ftp://example.com/",
            301,
            "a redirect's target is a path or an http or https URL: 'ftp://example.com/'",
        ),
        ("/a/", "https:/b/", 301, "a redirect's target is a path or an http or https URL: 'https:/b/'"),
        ("/a/", "//example.com/b/", 301, "a redirect's target is a path or an http or https URL: '//example.com/b/'"),
        (
            "/a/",
            "/b c/",
            301,
            "a redirect target's path holds only characters a browser sends without percent-encoding, "
            "since how a host matches an encoded one is undocumented: '/b c/'",
        ),
        ("/a/", "https://example.com/b c", 301, "a redirect's target holds no whitespace: 'https://example.com/b c'"),
        ("/a/", "/b/#x y", 301, "a redirect's target holds no whitespace: '/b/#x y'"),
        ("/a/", "/b/", 200, "a redirect's status is one of [301, 302, 303, 307, 308]: 200"),
        ("/a/", "/b/", 304, "a redirect's status is one of [301, 302, 303, 307, 308]: 304"),
    ],
)
def test_a_redirect_the_file_could_not_carry_is_refused(source: str, target: str, status: int, message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        Redirect(source, target, status)


def test_every_source_with_more_than_one_redirect_is_named_once() -> None:
    redirects = [Redirect("/b/", "/x/"), Redirect("/a/", "/x/"), Redirect("/b/", "/y/"), Redirect("/a/", "/y/")]

    with pytest.raises(ValueError, match=r"^sources with more than one redirect: /a/, /b/$"):
        redirects_file([*redirects, Redirect("/b/", "/z/")])


def test_as_many_redirects_as_the_host_reads_are_written() -> None:
    redirects = [Redirect(f"/{number}/", "/") for number in range(MAX_REDIRECTS)]

    assert redirects_file(redirects).count(b"\n") == MAX_REDIRECTS


def test_more_redirects_than_the_host_reads_are_refused() -> None:
    redirects = [Redirect(f"/{number}/", "/") for number in range(MAX_REDIRECTS + 1)]

    with pytest.raises(ValueError, match=r"^2001 redirects is more than the 2000 the host reads$"):
        redirects_file(redirects)


@pytest.mark.parametrize(("length", "refused"), [(MAX_REDIRECT_LINE, False), (MAX_REDIRECT_LINE + 1, True)])
def test_a_line_longer_than_the_host_reads_is_refused(length: int, refused: bool) -> None:
    # `/a/ ` and ` 301` are eight characters around the target.
    redirect = Redirect("/a/", "/" + "b" * (length - 9))

    if refused:
        with pytest.raises(ValueError, match=r"^lines longer than the 1000 characters the host reads: /a/ /b+ 301$"):
            redirects_file([redirect])
    else:
        assert len(redirects_file([redirect])) == length + 1


def test_urls_the_site_still_serves_or_redirects_are_preserved() -> None:
    check_preserved(["/", "/posts/a/", "/guide/"], ["/", "/posts/a/"], redirects=[Redirect("/guide/", "/")])


def test_every_url_neither_served_nor_redirected_is_named_once() -> None:
    previous = ["/", "/guide/", "/posts/a/", "/guide/"]

    with pytest.raises(
        ValueError,
        match=r"^URLs that were served before and are neither served nor redirected: /guide/, /posts/a/$",
    ):
        check_preserved(previous, ["/"])


def test_a_url_is_preserved_only_at_the_spelling_the_layout_serves() -> None:
    check_preserved(["/posts/a"], ["/posts/a/"], layout=HTML_SUFFIX)
    with pytest.raises(
        ValueError, match=r"^URLs that were served before and are neither served nor redirected: /posts/a/$"
    ):
        check_preserved(["/posts/a/"], ["/posts/a/"], layout=HTML_SUFFIX)


def test_every_long_line_is_named() -> None:
    long = "/" + "b" * MAX_REDIRECT_LINE
    redirects = [Redirect("/a/", long), Redirect("/c/", "/"), Redirect("/d/", long)]

    with pytest.raises(
        ValueError, match=f"^lines longer than the 1000 characters the host reads: /a/ {long} 301, /d/ {long} 301$"
    ):
        redirects_file(redirects)
