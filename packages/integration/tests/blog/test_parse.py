from __future__ import annotations

import tomllib
from datetime import date

import pytest
from integration.blog import Post
from integration.blog import parse_post
from pydantic import ValidationError
from without_html import render

FRONT_MATTER = '---\ntitle = "On trees"\npublished = 2026-05-17\ntags = ["design", "html"]\n---\n'


def body_of(markdown: str) -> str:
    """The rendered body of a post whose front matter is valid and whose body is `markdown`."""
    return render(parse_post("probe", f"{FRONT_MATTER}\n{markdown}").body)


def test_front_matter_becomes_the_posts_fields() -> None:
    assert parse_post("on-trees", f"{FRONT_MATTER}\nText.") == Post(
        slug="on-trees",
        title="On trees",
        published=date(2026, 5, 17),
        tags=("design", "html"),
        body=parse_post("on-trees", f"{FRONT_MATTER}\nText.").body,
    )
    assert body_of("Text.") == "<p>Text.</p>"


@pytest.mark.parametrize(
    ("target", "href"),
    [
        ("post:hello", "/posts/hello/"),
        ("post:trees#why-trees", "/posts/trees/#why-trees"),
        ("/tags/design/", "/tags/design/"),
        ("https://example.com/post:x", "https://example.com/post:x"),
    ],
)
def test_a_post_link_becomes_the_posts_url_and_any_other_passes_through(target: str, href: str) -> None:
    assert body_of(f"[x]({target})") == f'<p><a href="{href}">x</a></p>'


def test_a_links_title_is_kept() -> None:
    assert body_of('[x](post:hello "Say hello")') == '<p><a href="/posts/hello/" title="Say hello">x</a></p>'


def test_second_and_third_level_headings_get_an_id() -> None:
    assert body_of("## Why trees\n\n### And why not\n\n#### Small print") == (
        '<h2 id="why-trees">Why trees</h2><h3 id="and-why-not">And why not</h3><h4>Small print</h4>'
    )


def test_raw_html_passes_through() -> None:
    assert body_of('<aside class="note">Aside</aside>') == '<aside class="note">Aside</aside>'


@pytest.mark.parametrize(
    "front_matter",
    [
        "",
        '---\ntitle = "No date"\ntags = []\n---\n',
        '---\ntitle = "Extra"\npublished = 2026-05-17\ntags = []\ndraft = true\n---\n',
        '---\ntitle = "Bad date"\npublished = "someday"\ntags = []\n---\n',
    ],
)
def test_front_matter_that_does_not_parse_names_the_post(front_matter: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_post("broken", f"{front_matter}\nText.")

    assert caught.value.__notes__ == ["in the front matter of post 'broken'"]


def test_front_matter_that_is_not_toml_names_the_post() -> None:
    with pytest.raises(tomllib.TOMLDecodeError) as caught:
        parse_post("broken", "---\ntitle: YAML\n---\n")

    assert caught.value.__notes__ == ["in the front matter of post 'broken'"]
