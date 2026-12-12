from __future__ import annotations

import re

import pytest
from without_site import DIRECTORY_INDEX
from without_site import HTML_SUFFIX
from without_site import MAX_HEADER_LINE
from without_site import MAX_HEADER_RULES
from without_site import HeaderRule
from without_site import Layout
from without_site import headers_file
from without_site import immutable_rules

FOREVER = {"Cache-Control": "public, max-age=31536000, immutable"}


def test_each_rule_is_its_pattern_then_its_headers_indented_beneath_it() -> None:
    rules = [
        HeaderRule("/*", {"X-Frame-Options": "DENY", "Referrer-Policy": "same-origin"}),
        HeaderRule("/feed.xml", {"Content-Type": "application/atom+xml"}),
    ]

    assert headers_file(rules, ["/", "/feed.xml"]) == (
        b"/*\n  X-Frame-Options: DENY\n  Referrer-Policy: same-origin\n/feed.xml\n  Content-Type: application/atom+xml\n"
    )


@pytest.mark.parametrize(
    ("pattern", "url", "matches"),
    [
        ("/feed.xml", "/feed.xml", True),
        ("/feed.xml", "/feed.xml/", False),
        ("/assets/*", "/assets/a/b.css", True),
        ("/assets/*", "/assets/", True),
        ("/assets/*", "/assets", False),
        ("/*.css", "/a/b.css", True),
        ("/*.css", "/a/b.js", False),
        ("/a*a", "/a", False),
        ("/a*a", "/aa", True),
        ("/a*a", "/a/a", True),
    ],
)
def test_a_splat_matches_any_run_of_characters_between_its_prefix_and_suffix(
    pattern: str, url: str, matches: bool
) -> None:
    assert HeaderRule(pattern, {"X-Test": "1"}).matches(url) is matches


def test_a_rule_is_checked_against_the_urls_its_layout_serves() -> None:
    rule = HeaderRule("/posts/a", {"X-Robots-Tag": "noindex"})

    assert headers_file([rule], ["/posts/a/"], layout=HTML_SUFFIX) == b"/posts/a\n  X-Robots-Tag: noindex\n"
    with pytest.raises(ValueError, match=f"^{re.escape("header rules that match none of the site's URLs: /posts/a")}$"):
        headers_file([rule], ["/posts/a/"], layout=DIRECTORY_INDEX)


def test_every_rule_that_matches_none_of_the_sites_urls_is_named() -> None:
    rules = [HeaderRule("/style.css", {"X-A": "1"}), HeaderRule("/", {"X-B": "1"}), HeaderRule("/api/*", {"X-C": "1"})]

    with pytest.raises(
        ValueError, match=f"^{re.escape("header rules that match none of the site's URLs: /style.css, /api/*")}$"
    ):
        headers_file(rules, ["/", "/style.3f9a1c0b7d2e.css"])


def test_a_header_two_rules_set_on_one_url_is_refused_whatever_its_case() -> None:
    rules = [HeaderRule("/*", {"Cache-Control": "no-cache"}), HeaderRule("/assets/*", {"cache-control": "max-age=60"})]

    with pytest.raises(
        ValueError,
        match=f"^{re.escape('headers more than one rule sets on the same URL:\n/assets/a.css gets Cache-Control from both /* and /assets/*')}$",
    ):
        headers_file(rules, ["/", "/assets/a.css"])


def test_two_rules_may_set_different_headers_on_one_url_and_the_same_header_on_different_urls() -> None:
    rules = [
        HeaderRule("/*", {"X-Frame-Options": "DENY"}),
        HeaderRule("/assets/*", {"Cache-Control": "max-age=60"}),
        HeaderRule("/", {"Cache-Control": "no-cache"}),
    ]

    assert headers_file(rules, ["/", "/assets/a.css"]).count(b"\n") == 6


def test_as_many_rules_as_the_host_reads_are_written() -> None:
    rules = [HeaderRule(f"/{number}.txt", {"X-Test": "1"}) for number in range(MAX_HEADER_RULES)]

    assert headers_file(rules, [rule.pattern for rule in rules]).count(b"X-Test") == MAX_HEADER_RULES


def test_more_rules_than_the_host_reads_are_refused() -> None:
    rules = [HeaderRule(f"/{number}.txt", {"X-Test": "1"}) for number in range(MAX_HEADER_RULES + 1)]

    with pytest.raises(ValueError, match=r"^101 header rules is more than the 100 the host reads$"):
        headers_file(rules, [rule.pattern for rule in rules])


@pytest.mark.parametrize(("value_length", "refused"), [(MAX_HEADER_LINE - 7, False), (MAX_HEADER_LINE - 6, True)])
def test_a_line_longer_than_the_host_reads_is_refused(value_length: int, refused: bool) -> None:
    rule = HeaderRule("/", {"X-A": "v" * value_length})  # `  X-A: ` is seven characters, plus the value

    if refused:
        with pytest.raises(ValueError, match=r"^lines longer than the 2000 characters the host reads: X-A: v+$"):
            headers_file([rule], ["/"])
    else:
        assert len(headers_file([rule], ["/"]).splitlines()[1]) == MAX_HEADER_LINE


def test_a_long_pattern_is_refused_too() -> None:
    pattern = "/" + "p" * MAX_HEADER_LINE

    with pytest.raises(ValueError, match=f"^lines longer than the 2000 characters the host reads: {pattern}$"):
        headers_file([HeaderRule(pattern, {"X-A": "1"})], [pattern])


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        ("assets/*", "a header rule's pattern is a URL path starting with '/': 'assets/*'"),
        ("https://example.com/*", "a header rule's pattern is a URL path starting with '/': 'https://example.com/*'"),
        ("/a/*/*.css", "a header rule's pattern has at most one '*': '/a/*/*.css'"),
        (
            "/posts/:slug",
            "a header rule's pattern holds no ':name', which the host reads as a placeholder: '/posts/:slug'",
        ),
        (
            "/café/",
            "a header rule's pattern holds only characters a browser sends without percent-encoding, "
            "since how a host matches an encoded one is undocumented: '/café/'",
        ),
        (
            "/a b",
            "a header rule's pattern holds only characters a browser sends without percent-encoding, "
            "since how a host matches an encoded one is undocumented: '/a b'",
        ),
    ],
)
def test_a_pattern_the_host_would_read_differently_is_refused(pattern: str, message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        HeaderRule(pattern, {"X-A": "1"})


def test_a_pattern_may_hold_a_colon_before_something_other_than_a_letter() -> None:
    assert HeaderRule("/time/12:30", {"X-A": "1"}).pattern == "/time/12:30"


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({}, "a header rule sets at least one header: '/'"),
        ({"X Frame": "DENY"}, "a header's name is an HTTP token not starting with '!': 'X Frame'"),
        ({"!X-Frame": "DENY"}, "a header's name is an HTTP token not starting with '!': '!X-Frame'"),
        ({"": "DENY"}, "a header's name is an HTTP token not starting with '!': ''"),
        ({"X-A": ""}, "a header's value is one line, not empty, with no space at either end: X-A: ''"),
        ({"X-A": " a"}, "a header's value is one line, not empty, with no space at either end: X-A: ' a'"),
        ({"X-A": "a "}, "a header's value is one line, not empty, with no space at either end: X-A: 'a '"),
        (
            {"X-A": "a\nX-B: b"},
            "a header's value is one line, not empty, with no space at either end: X-A: 'a\\nX-B: b'",
        ),
        ({"X-A": "a\rb"}, "a header's value is one line, not empty, with no space at either end: X-A: 'a\\rb'"),
        ({"X-A": "a\0b"}, "a header's value is one line, not empty, with no space at either end: X-A: 'a\\x00b'"),
    ],
)
def test_a_header_the_file_could_not_carry_is_refused(headers: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        HeaderRule("/", headers)


def test_fingerprinted_files_alone_in_a_directory_share_one_rule_for_it() -> None:
    files = ["/", "/posts/a/", "/assets/style.3f9a.css", "/assets/fonts/a.1b2c.woff2"]

    assert immutable_rules(["/assets/style.3f9a.css", "/assets/fonts/a.1b2c.woff2"], files) == (
        HeaderRule("/assets/*", FOREVER),
    )


def test_a_fingerprinted_file_beside_other_files_gets_a_rule_of_its_own() -> None:
    files = ["/", "/style.3f9a.css", "/posts/a/", "/posts/a/photo.jpg", "/posts/a/chart.1b2c.svg"]

    assert immutable_rules(["/style.3f9a.css", "/posts/a/chart.1b2c.svg"], files) == (
        HeaderRule("/posts/a/chart.1b2c.svg", FOREVER),
        HeaderRule("/style.3f9a.css", FOREVER),
    )


def test_a_directory_holding_a_page_gets_no_rule_since_its_own_url_matches() -> None:
    files = ["/", "/gallery/", "/gallery/a.1b2c.jpg"]

    assert immutable_rules(["/gallery/a.1b2c.jpg"], files) == (HeaderRule("/gallery/a.1b2c.jpg", FOREVER),)


def test_under_html_suffix_a_page_beside_a_directory_does_not_stop_its_rule() -> None:
    files = ["/", "/gallery/", "/gallery/a.1b2c.jpg"]

    assert immutable_rules(["/gallery/a.1b2c.jpg"], files, layout=HTML_SUFFIX) == (HeaderRule("/gallery/*", FOREVER),)


def test_the_shallowest_directory_holding_only_fingerprinted_files_is_chosen() -> None:
    files = ["/", "/a/b/c.1b2c.css", "/a/b/d/e.3f9a.js", "/a/x.5d6e.png"]

    assert immutable_rules(["/a/b/c.1b2c.css", "/a/b/d/e.3f9a.js", "/a/x.5d6e.png"], files) == (
        HeaderRule("/a/*", FOREVER),
    )


def test_a_site_of_nothing_but_fingerprinted_files_is_one_rule_for_everything() -> None:
    assert immutable_rules(["/a.1b2c.css"], ["/a.1b2c.css"]) == (HeaderRule("/*", FOREVER),)


def test_no_fingerprinted_files_need_no_rules() -> None:
    assert immutable_rules([], ["/", "/style.css"]) == ()


def test_a_fingerprinted_path_the_site_does_not_serve_is_refused() -> None:
    with pytest.raises(
        ValueError, match=r"^fingerprinted paths the site does not serve: /a\.1b2c\.css, /b\.3f9a\.css$"
    ):
        immutable_rules(["/b.3f9a.css", "/a.1b2c.css", "/style.5d6e.css"], ["/", "/style.5d6e.css"])


def test_the_immutable_rules_and_the_sites_other_rules_make_a_file_that_passes_its_checks() -> None:
    files = ["/", "/posts/a/", "/assets/style.3f9a.css"]
    rules = [*immutable_rules(["/assets/style.3f9a.css"], files), HeaderRule("/*", {"X-Frame-Options": "DENY"})]

    assert headers_file(rules, files) == (
        b"/assets/*\n  Cache-Control: public, max-age=31536000, immutable\n/*\n  X-Frame-Options: DENY\n"
    )


def test_a_custom_layouts_urls_are_the_ones_matched() -> None:
    layout = Layout(file_for=DIRECTORY_INDEX.file_for, url_for=lambda path: f"/en{path}")

    assert immutable_rules(["/a.1b2c.css"], ["/", "/a.1b2c.css"], layout=layout) == (
        HeaderRule("/en/a.1b2c.css", FOREVER),
    )


def test_a_value_may_hold_any_text_on_one_line() -> None:
    assert HeaderRule("/", {"X-Test": 'XX; a=1, b="two"\tX'}).headers == {"X-Test": 'XX; a=1, b="two"\tX'}


def test_every_clash_is_named_on_a_line_of_its_own() -> None:
    rules = [HeaderRule("/*", {"Cache-Control": "no-cache"}), HeaderRule("/a*", {"Cache-Control": "max-age=60"})]

    message = (
        "headers more than one rule sets on the same URL:\n"
        "/a.css gets Cache-Control from both /* and /a*\n"
        "/a.js gets Cache-Control from both /* and /a*"
    )

    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        headers_file(rules, ["/a.css", "/a.js"])


def test_every_long_line_is_named() -> None:
    rule = HeaderRule("/", {"X-A": "a" * MAX_HEADER_LINE, "X-B": "b" * MAX_HEADER_LINE})

    with pytest.raises(ValueError, match=r"^lines longer than the 2000 characters the host reads: X-A: a+, X-B: b+$"):
        headers_file([rule], ["/"])
