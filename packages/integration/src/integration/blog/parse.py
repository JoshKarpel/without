"""
The blog's parse phase: a markdown post's source into a `Post`, a value later phases
build from.

Everything here is pure: a post arrives as its slug and its text, never as a file, so
`parse_post` can be cached on exactly what it reads. Where a post is written
(`post_path`) is a function of its slug alone, which is what lets one post link to
another before either is parsed.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from markdown_it.tree import SyntaxTreeNode
from mdit_py_plugins.anchors import anchors_plugin
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import ValidationError
from without_html import Child
from without_html import Node
from without_html import a
from without_markdown import RAW_HTML
from without_markdown import RENDERERS
from without_markdown import converter
from without_markdown import gfm

# A link target naming another post by its slug, `post:trees` or `post:trees#why-trees`,
# which the `link` renderer turns into that post's URL while the markdown is converted.
POST_SCHEME = "post:"


class FrontMatter(BaseModel):
    """
    The TOML between a post's `---` fences, parsed: every field is required and no
    other is allowed, so a typo in a key fails the build rather than going unread.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    published: date
    tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Post:
    """
    One post, parsed: its front matter in typed fields and its body as a tree.

    Frozen and holding only hashable values, so it can be a cached function's argument.
    """

    slug: str
    title: str
    published: date
    tags: tuple[str, ...]
    body: tuple[Child, ...]


def post_path(slug: str) -> str:
    """The URL path a post is written at, which a `post:` link to it resolves to."""
    return f"/posts/{slug}/"


def link(node: SyntaxTreeNode, children: tuple[Child, ...]) -> Node:
    """
    A link, with a `post:` target turned into the post's URL, and its title, if the
    markdown gave one (`[x](post:trees "On trees")`), kept.

    Any other target passes through as written; `check_links` is what proves that a
    `post:` slug, and any `#fragment` after it, names something the site has.
    """
    href = str(node.attrs["href"])
    if href.startswith(POST_SCHEME):
        slug, hash_, fragment = href.removeprefix(POST_SCHEME).partition("#")
        href = f"{post_path(slug)}{hash_}{fragment}"
    title = node.attrs.get("title")
    return a(attrs={"href": href, "title": None if title is None else str(title)}, children=children)


# The blog's own converter. Raw HTML passes through, since the blog's author wrote every
# post, and second- and third-level headings get an `id` from `anchors_plugin`, which the
# default heading renderer carries, so a `post:slug#heading` link has a target. The
# parser is made here and held only by this converter, so nothing else can reconfigure it.
convert = converter(
    {**RENDERERS, **RAW_HTML, "link": link},
    gfm().use(anchors_plugin, min_level=2, max_level=3),
)


@lru_cache(maxsize=4096)
def parse_post(slug: str, source: str) -> Post:
    """
    The post named `slug` whose markdown is `source`.

    Takes the text rather than the file's path, so the cache key changes exactly when
    the post does. Raises `tomllib.TOMLDecodeError` or pydantic's `ValidationError` for
    front matter that does not parse, with a note naming the post.
    """
    document = convert(source)
    try:
        front_matter = FrontMatter.model_validate(tomllib.loads(document.front_matter or ""))
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        error.add_note(f"in the front matter of post {slug!r}")
        raise
    return Post(
        slug=slug,
        title=front_matter.title,
        published=front_matter.published,
        tags=front_matter.tags,
        body=document.body,
    )
